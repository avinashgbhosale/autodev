import base64
import json
import os
import posixpath
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from .github import GitHubClient, GitHubError, parse_repo
from .sandbox import Sandbox, quote

MODEL_OUTPUT_LIMIT = 10_000
UI_OUTPUT_LIMIT = 50_000


def clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n... [{len(text) - limit} characters omitted] ...\n{text[-half:]}"


@dataclass
class ToolResult:
    output: str
    ok: bool = True
    extra: dict = field(default_factory=dict)


@dataclass
class ToolContext:
    session_id: str
    sandbox: Sandbox
    github: GitHubClient
    data_dir: str
    command_timeout: int = 180
    on_plan: Optional[Callable[[list], None]] = None


def _fn(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {"type": "object", "properties": properties, "required": required},
        },
    }


TOOL_SCHEMAS = [
    _fn(
        "update_plan",
        "Record or update the task plan shown to the user. Send the full list every time.",
        {
            "steps": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "title": {"type": "string"},
                        "status": {"type": "string", "enum": ["pending", "in_progress", "completed"]},
                    },
                    "required": ["title", "status"],
                },
            }
        },
        ["steps"],
    ),
    _fn(
        "shell",
        "Run a bash command in the sandbox. Each call starts in /workspace unless cwd is given; "
        "state such as `cd` does not carry over. Start long-running servers in the background "
        "(`nohup cmd > log 2>&1 &`).",
        {
            "command": {"type": "string"},
            "cwd": {"type": "string", "description": "Working directory, relative to /workspace."},
            "timeout": {"type": "integer", "description": "Seconds before the command is killed."},
        },
        ["command"],
    ),
    _fn(
        "read_file",
        "Read a text file. Paths are relative to /workspace.",
        {
            "path": {"type": "string"},
            "start_line": {"type": "integer"},
            "end_line": {"type": "integer"},
        },
        ["path"],
    ),
    _fn(
        "write_file",
        "Create or overwrite a file with the given content.",
        {"path": {"type": "string"}, "content": {"type": "string"}},
        ["path", "content"],
    ),
    _fn(
        "edit_file",
        "Replace one exact occurrence of old_text with new_text in a file. "
        "old_text must match the file exactly and appear once.",
        {"path": {"type": "string"}, "old_text": {"type": "string"}, "new_text": {"type": "string"}},
        ["path", "old_text", "new_text"],
    ),
    _fn(
        "browser",
        "Drive a Chromium browser. Every action returns the page URL, title, visible text and a numbered "
        "list of interactive elements; use those numbers as element_id.",
        {
            "action": {
                "type": "string",
                "enum": ["goto", "click", "type", "press", "scroll", "back", "read"],
            },
            "url": {"type": "string", "description": "For goto."},
            "element_id": {"type": "integer", "description": "For click and type."},
            "text": {"type": "string", "description": "For type."},
            "submit": {"type": "boolean", "description": "For type: press Enter afterwards."},
            "key": {"type": "string", "description": "For press, e.g. Enter, Escape, ArrowDown."},
            "direction": {"type": "string", "enum": ["up", "down"], "description": "For scroll."},
        },
        ["action"],
    ),
    _fn(
        "git_clone",
        "Clone a GitHub repository into /workspace/<name>, using the configured credentials.",
        {
            "repo": {"type": "string", "description": "owner/name or a github.com URL."},
            "branch": {"type": "string"},
        },
        ["repo"],
    ),
    _fn(
        "git_push",
        "Push a branch of a cloned repository to origin, using the configured credentials. "
        "Commit with the shell tool first.",
        {
            "repo_dir": {"type": "string", "description": "Repository directory relative to /workspace."},
            "branch": {"type": "string"},
        },
        ["repo_dir", "branch"],
    ),
    _fn(
        "create_pull_request",
        "Open a pull request on GitHub for a branch that was already pushed.",
        {
            "repo": {"type": "string", "description": "owner/name"},
            "title": {"type": "string"},
            "body": {"type": "string"},
            "head": {"type": "string", "description": "Branch with the changes."},
            "base": {"type": "string", "description": "Target branch; defaults to the repository default."},
        },
        ["repo", "title", "head"],
    ),
]


async def update_plan(ctx: ToolContext, steps: list) -> ToolResult:
    cleaned = []
    for step in steps:
        if not isinstance(step, dict) or not step.get("title"):
            return ToolResult("Each step needs a title and a status.", ok=False)
        status = step.get("status", "pending")
        if status not in ("pending", "in_progress", "completed"):
            status = "pending"
        cleaned.append({"title": str(step["title"]), "status": status})
    if ctx.on_plan:
        ctx.on_plan(cleaned)
    return ToolResult("Plan updated.", extra={"plan": cleaned})


async def shell(ctx: ToolContext, command: str, cwd: Optional[str] = None, timeout: Optional[int] = None) -> ToolResult:
    limit = max(1, min(int(timeout or ctx.command_timeout), 1800))
    code, out = await ctx.sandbox.exec(command, cwd=cwd, timeout=limit)
    return ToolResult(f"exit code: {code}\n{out}".rstrip(), ok=code == 0, extra={"exit_code": code})


async def read_file(
    ctx: ToolContext, path: str, start_line: Optional[int] = None, end_line: Optional[int] = None
) -> ToolResult:
    try:
        raw = await ctx.sandbox.read_file(path)
    except FileNotFoundError:
        return ToolResult(f"File not found: {path}", ok=False)
    except IsADirectoryError:
        return ToolResult(f"{path} is a directory. Use the shell tool to list it.", ok=False)
    if b"\x00" in raw[:8000]:
        return ToolResult(f"{path} is a binary file ({len(raw)} bytes).", ok=False)
    lines = raw.decode("utf-8", errors="replace").splitlines()
    first = max(1, int(start_line or 1))
    last = min(len(lines), int(end_line or len(lines)))
    body = "\n".join(f"{n:>5}  {lines[n - 1]}" for n in range(first, last + 1))
    return ToolResult(body or "(empty file)")


async def write_file(ctx: ToolContext, path: str, content: str) -> ToolResult:
    await ctx.sandbox.write_file(path, content.encode("utf-8"))
    return ToolResult(f"Wrote {len(content.splitlines())} lines to {path}.")


async def edit_file(ctx: ToolContext, path: str, old_text: str, new_text: str) -> ToolResult:
    try:
        raw = await ctx.sandbox.read_file(path)
    except FileNotFoundError:
        return ToolResult(f"File not found: {path}", ok=False)
    except IsADirectoryError:
        return ToolResult(f"{path} is a directory.", ok=False)
    text = raw.decode("utf-8", errors="replace")
    count = text.count(old_text) if old_text else 0
    if count == 0:
        return ToolResult("old_text was not found in the file. Read the file and copy the text exactly.", ok=False)
    if count > 1:
        return ToolResult(f"old_text appears {count} times. Include more surrounding lines so it is unique.", ok=False)
    await ctx.sandbox.write_file(path, text.replace(old_text, new_text, 1).encode("utf-8"))
    return ToolResult(f"Edited {path}.")


async def browser(ctx: ToolContext, action: str, **params: Any) -> ToolResult:
    payload = base64.b64encode(json.dumps({"action": action, **params}).encode()).decode()
    code, out = await ctx.sandbox.exec(
        "python3 /opt/agent/browserctl.py", timeout=90, env={"BROWSER_CMD": payload}
    )
    try:
        data = json.loads(out.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return ToolResult(f"Browser failed: {out.strip()[-1500:]}", ok=False)
    if not data.get("ok"):
        return ToolResult(f"Browser error: {data.get('error', 'unknown error')}", ok=False)
    extra: dict = {"url": data.get("url"), "title": data.get("title")}
    shot = data.get("screenshot")
    if shot:
        try:
            image = await ctx.sandbox.read_file(shot)
        except (FileNotFoundError, IsADirectoryError):
            image = b""
        if image:
            folder = os.path.join(ctx.data_dir, "screenshots", ctx.session_id)
            os.makedirs(folder, exist_ok=True)
            name = posixpath.basename(shot)
            with open(os.path.join(folder, name), "wb") as fh:
                fh.write(image)
            extra["screenshot"] = name
    elements = "\n".join(data.get("elements") or []) or "(none)"
    text = clip(data.get("text") or "", 4000)
    return ToolResult(
        f"URL: {data.get('url')}\nTitle: {data.get('title')}\n\nInteractive elements:\n{elements}\n\nPage text:\n{text}",
        extra=extra,
    )


async def git_clone(ctx: ToolContext, repo: str, branch: Optional[str] = None) -> ToolResult:
    try:
        owner, name = parse_repo(repo)
    except GitHubError as exc:
        return ToolResult(str(exc), ok=False)
    cmd = f"git clone https://github.com/{owner}/{name}.git {quote(name)}"
    if branch:
        cmd += f" --branch {quote(branch)}"
    code, out = await ctx.sandbox.exec(cmd, timeout=600, env=ctx.github.git_env())
    if code != 0:
        hint = "" if ctx.github.configured else " No GitHub token is configured, so only public repositories can be cloned."
        return ToolResult(f"Clone failed (exit code {code}).{hint}\n{out}", ok=False)
    return ToolResult(f"Cloned {owner}/{name} into /workspace/{name}.\n{out}".rstrip())


async def git_push(ctx: ToolContext, repo_dir: str, branch: str) -> ToolResult:
    if not ctx.github.configured:
        return ToolResult("Cannot push: no GitHub token is configured. Tell the user to set GITHUB_TOKEN.", ok=False)
    code, out = await ctx.sandbox.exec(
        f"git push -u origin {quote(branch)}", cwd=repo_dir, timeout=300, env=ctx.github.git_env()
    )
    return ToolResult(f"exit code: {code}\n{out}".rstrip(), ok=code == 0)


async def create_pull_request(
    ctx: ToolContext, repo: str, title: str, head: str, body: str = "", base: Optional[str] = None
) -> ToolResult:
    try:
        owner, name = parse_repo(repo)
        pr = await ctx.github.create_pull_request(owner, name, title, body, head, base)
    except GitHubError as exc:
        return ToolResult(str(exc), ok=False)
    return ToolResult(f"Opened pull request #{pr['number']}: {pr['url']}", extra={"pr_url": pr["url"]})


HANDLERS = {
    "update_plan": update_plan,
    "shell": shell,
    "read_file": read_file,
    "write_file": write_file,
    "edit_file": edit_file,
    "browser": browser,
    "git_clone": git_clone,
    "git_push": git_push,
    "create_pull_request": create_pull_request,
}


async def run_tool(ctx: ToolContext, name: str, raw_args: str) -> tuple[dict, ToolResult]:
    handler = HANDLERS.get(name)
    if handler is None:
        return {}, ToolResult(f"Unknown tool '{name}'. Available: {', '.join(HANDLERS)}.", ok=False)
    try:
        args = json.loads(raw_args or "{}")
        if not isinstance(args, dict):
            raise ValueError("arguments must be a JSON object")
    except ValueError as exc:
        return {}, ToolResult(f"Tool arguments were not valid JSON: {exc}", ok=False)
    try:
        return args, await handler(ctx, **args)
    except TypeError as exc:
        return args, ToolResult(f"Bad arguments for {name}: {exc}", ok=False)
    except Exception as exc:  # the agent should see the failure and adapt
        return args, ToolResult(f"{name} failed: {type(exc).__name__}: {exc}", ok=False)
