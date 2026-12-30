import asyncio
import json
import os
import subprocess
from typing import Optional

import pytest

from app.agent import AgentManager
from app.config import Settings
from app.github import GitHubClient
from app.store import Store


class FakeLLM:
    """Replays scripted assistant messages and records what it was sent."""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls = []
        self.gate: Optional[asyncio.Event] = None

    async def chat(self, messages, tools):
        self.calls.append([dict(m) for m in messages])
        if self.gate is not None:
            await self.gate.wait()
        if not self.replies:
            return {"role": "assistant", "content": "done"}
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def tool_call(name, call_id="c1", **args):
    return {
        "role": "assistant",
        "content": None,
        "tool_calls": [{"id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}],
    }


class LocalSandbox:
    """Runs commands in a temp directory instead of a container."""

    def __init__(self, root):
        self.root = str(root)
        self.removed = False
        self.envs = []

    def _path(self, path):
        return os.path.normpath(os.path.join(self.root, path))

    async def start(self):
        os.makedirs(self.root, exist_ok=True)

    async def exec(self, command, cwd=None, timeout=180, env=None):
        self.envs.append(env or {})
        proc = subprocess.run(
            ["bash", "-c", command],
            cwd=self._path(cwd) if cwd else self.root,
            env={**os.environ, **(env or {})},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            timeout=timeout,
        )
        return proc.returncode, proc.stdout.decode()

    async def read_file(self, path):
        with open(self._path(path), "rb") as fh:
            return fh.read()

    async def write_file(self, path, content):
        full = self._path(path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(content)

    async def remove(self):
        self.removed = True


@pytest.fixture
def make_manager(tmp_path):
    def build(replies, github_token=""):
        settings = Settings()
        settings.data_dir = str(tmp_path / "data")
        settings.max_steps = 8
        llm = FakeLLM(replies)
        sandboxes = {}

        def factory(sid):
            sandboxes.setdefault(sid, LocalSandbox(tmp_path / "ws" / sid))
            return sandboxes[sid]

        manager = AgentManager(settings, Store(":memory:"), llm, GitHubClient(github_token), factory)
        manager.test_llm = llm
        manager.test_sandboxes = sandboxes
        return manager

    return build


async def wait_idle(manager, sid, timeout=10):
    task = manager.runners[sid].task
    await asyncio.wait_for(asyncio.shield(task), timeout)
