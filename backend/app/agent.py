import asyncio
import logging
from typing import Callable, Optional

from .config import Settings
from .github import GitHubClient
from .llm import LLMClient, LLMError
from .sandbox import DockerSandbox, Sandbox
from .store import Store
from .tools import MODEL_OUTPUT_LIMIT, TOOL_SCHEMAS, UI_OUTPUT_LIMIT, ToolContext, clip, run_tool

log = logging.getLogger("autodev.agent")

SYSTEM_PROMPT = """You are an autonomous software engineer. You work inside a Linux sandbox with a shell, \
a file editor, git, Python, Node.js and a Chromium browser. The working directory is /workspace.

How to work:
- Start every task by calling update_plan with a short list of concrete steps. Keep it current: mark a step \
in_progress when you start it and completed when it is done.
- Do the work with tools. Never claim something works without running it: run the code, the tests or the build.
- Inspect before you edit: list directories and read files first. Prefer edit_file for small changes and \
write_file for new files.
- When a command fails, read the error, fix the cause and try again. Do not repeat the same failing command.
- Use the browser tool to read documentation or to check a web page you built.
- For work on a GitHub repository: git_clone it, create a new branch with the shell, make and verify the change, \
commit with the shell, then git_push and create_pull_request. Never push to the default branch.
- Ask the user only when you cannot proceed without their input.

When the task is finished, or you need the user, reply with plain text and no tool call. Keep that reply short: \
what you did, how you verified it, and any link the user needs."""

CONTEXT_CHAR_BUDGET = 240_000


def trim_context(messages: list[dict], budget: int = CONTEXT_CHAR_BUDGET) -> list[dict]:
    """Shorten the oldest tool outputs once the transcript outgrows the budget."""

    def size(msgs: list[dict]) -> int:
        return sum(len(str(m.get("content") or "")) + len(str(m.get("tool_calls") or "")) for m in msgs)

    total = size(messages)
    if total <= budget:
        return messages
    trimmed = [dict(m) for m in messages]
    for msg in trimmed[:-6]:
        if total <= budget:
            break
        content = msg.get("content") or ""
        if msg.get("role") == "tool" and len(content) > 300:
            msg["content"] = content[:200] + "\n[older output removed to save space]"
            total -= len(content) - len(msg["content"])
    return trimmed


class SessionRunner:
    def __init__(self, manager: "AgentManager", session_id: str, sandbox: Sandbox):
        self.manager = manager
        self.session_id = session_id
        self.sandbox = sandbox
        self.messages: list[dict] = manager.store.load_messages(session_id)
        self.pending: list[str] = []
        self.task: Optional[asyncio.Task] = None

    def emit(self, type_: str, data: dict) -> None:
        self.manager.emit(self.session_id, type_, data)

    def set_status(self, status: str) -> None:
        self.manager.store.set_status(self.session_id, status)
        self.emit("status", {"status": status})

    def add_user_message(self, text: str) -> None:
        self.emit("user_message", {"text": text})
        self.pending.append(text)
        if self.task is None or self.task.done():
            self.task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self.task and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass

    def _drain_pending(self) -> None:
        while self.pending:
            self.messages.append({"role": "user", "content": self.pending.pop(0)})

    def _repair_tool_calls(self) -> None:
        """A stop can land between a tool call and its result; the API rejects that transcript, and
        the page would show the call as still running."""
        answered = {m.get("tool_call_id") for m in self.messages if m.get("role") == "tool"}
        fixed: list[dict] = []
        for msg in self.messages:
            fixed.append(msg)
            for call in msg.get("tool_calls") or []:
                if call["id"] not in answered:
                    fixed.append({"role": "tool", "tool_call_id": call["id"], "content": "Interrupted by the user."})
                    self.emit(
                        "tool_result",
                        {"id": call["id"], "name": call["function"]["name"], "ok": False, "output": "Interrupted."},
                    )
        self.messages = fixed

    async def _run(self) -> None:
        settings = self.manager.settings
        self.set_status("running")
        try:
            if not self.messages:
                self.messages.append({"role": "system", "content": SYSTEM_PROMPT})
            self._repair_tool_calls()
            await self.sandbox.start()
            ctx = ToolContext(
                session_id=self.session_id,
                sandbox=self.sandbox,
                github=self.manager.github,
                data_dir=settings.data_dir,
                command_timeout=settings.command_timeout,
                on_plan=lambda steps: self.emit("plan", {"steps": steps}),
            )
            steps = 0
            while True:
                self._drain_pending()
                if steps >= settings.max_steps:
                    self.emit(
                        "assistant_message",
                        {"text": f"I stopped after {settings.max_steps} steps. Send a message to let me continue."},
                    )
                    break
                steps += 1
                reply = await self.manager.llm.chat(trim_context(self.messages), TOOL_SCHEMAS)
                calls = reply.get("tool_calls") or []
                text = (reply.get("content") or "").strip()
                assistant: dict = {"role": "assistant", "content": text}
                if calls:
                    assistant["tool_calls"] = [
                        {
                            "id": c.get("id") or f"call_{steps}_{i}",
                            "type": "function",
                            "function": {
                                "name": c["function"]["name"],
                                "arguments": c["function"].get("arguments") or "{}",
                            },
                        }
                        for i, c in enumerate(calls)
                    ]
                self.messages.append(assistant)
                if text:
                    self.emit("assistant_message", {"text": text})
                if not calls:
                    self.manager.store.save_messages(self.session_id, self.messages)
                    if self.pending:
                        continue
                    if not text:
                        self.emit("assistant_message", {"text": "(The model returned an empty reply.)"})
                    break
                for call in assistant["tool_calls"]:
                    name = call["function"]["name"]
                    raw = call["function"]["arguments"]
                    self.emit("tool_call", {"id": call["id"], "name": name, "arguments": raw})
                    _, result = await run_tool(ctx, name, raw)
                    self.emit(
                        "tool_result",
                        {
                            "id": call["id"],
                            "name": name,
                            "ok": result.ok,
                            "output": clip(result.output, UI_OUTPUT_LIMIT),
                            **result.extra,
                        },
                    )
                    self.messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call["id"],
                            "content": clip(result.output, MODEL_OUTPUT_LIMIT),
                        }
                    )
                self.manager.store.save_messages(self.session_id, self.messages)
            self.set_status("waiting")
        except asyncio.CancelledError:
            self._repair_tool_calls()
            self.manager.store.save_messages(self.session_id, self.messages)
            self.set_status("stopped")
            raise
        except LLMError as exc:
            self.manager.store.save_messages(self.session_id, self.messages)
            self.emit("error", {"message": str(exc)})
            self.set_status("error")
        except Exception as exc:
            log.exception("session %s failed", self.session_id)
            self.manager.store.save_messages(self.session_id, self.messages)
            self.emit("error", {"message": f"{type(exc).__name__}: {exc}"})
            self.set_status("error")


class AgentManager:
    def __init__(
        self,
        settings: Settings,
        store: Store,
        llm: LLMClient,
        github: GitHubClient,
        sandbox_factory: Optional[Callable[[str], Sandbox]] = None,
    ):
        self.settings = settings
        self.store = store
        self.llm = llm
        self.github = github
        self.sandbox_factory = sandbox_factory or self._docker_sandbox
        self.runners: dict[str, SessionRunner] = {}
        self.subscribers: dict[str, set[asyncio.Queue]] = {}
        for sid in store.interrupted_sessions():
            store.set_status(sid, "stopped")
            store.add_event(sid, "status", {"status": "stopped"})

    def _docker_sandbox(self, session_id: str) -> Sandbox:
        s = self.settings
        env = {
            "GIT_AUTHOR_NAME": s.git_author_name,
            "GIT_AUTHOR_EMAIL": s.git_author_email,
            "GIT_COMMITTER_NAME": s.git_author_name,
            "GIT_COMMITTER_EMAIL": s.git_author_email,
        }
        return DockerSandbox(session_id, s.sandbox_image, s.sandbox_memory, env)

    def emit(self, session_id: str, type_: str, data: dict) -> dict:
        event = self.store.add_event(session_id, type_, data)
        for queue in self.subscribers.get(session_id, ()):
            queue.put_nowait(event)
        return event

    def subscribe(self, session_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        self.subscribers.setdefault(session_id, set()).add(queue)
        return queue

    def unsubscribe(self, session_id: str, queue: asyncio.Queue) -> None:
        self.subscribers.get(session_id, set()).discard(queue)

    def runner(self, session_id: str) -> SessionRunner:
        if session_id not in self.runners:
            self.runners[session_id] = SessionRunner(self, session_id, self.sandbox_factory(session_id))
        return self.runners[session_id]

    def create_session(self, prompt: str, repo: Optional[str] = None) -> dict:
        title = " ".join(prompt.split())[:80] or "New session"
        session = self.store.create_session(title, repo)
        text = prompt
        if repo:
            text = f"{prompt}\n\nThis task is about the GitHub repository {repo}. Clone it first."
        runner = self.runner(session["id"])
        runner.emit("user_message", {"text": prompt})
        runner.pending.append(text)
        runner.task = asyncio.create_task(runner._run())
        return session

    def send_message(self, session_id: str, text: str) -> None:
        self.runner(session_id).add_user_message(text)

    async def stop(self, session_id: str) -> None:
        if session_id in self.runners:
            await self.runners[session_id].stop()

    async def delete(self, session_id: str) -> None:
        await self.stop(session_id)
        runner = self.runners.pop(session_id, None)
        sandbox = runner.sandbox if runner else self.sandbox_factory(session_id)
        try:
            await sandbox.remove()
        except Exception:
            log.exception("could not remove sandbox for %s", session_id)
        self.store.delete_session(session_id)

    async def shutdown(self) -> None:
        for sid in list(self.runners):
            await self.stop(sid)
