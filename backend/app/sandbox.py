import asyncio
import io
import posixpath
import shlex
import tarfile
from typing import Optional, Protocol

WORKDIR = "/workspace"


def resolve(path: str) -> str:
    return posixpath.normpath(posixpath.join(WORKDIR, path))


class Sandbox(Protocol):
    async def start(self) -> None: ...

    async def exec(
        self, command: str, cwd: Optional[str] = None, timeout: int = 180, env: Optional[dict] = None
    ) -> tuple[int, str]: ...

    async def read_file(self, path: str) -> bytes: ...

    async def write_file(self, path: str, content: bytes) -> None: ...

    async def remove(self) -> None: ...


class DockerSandbox:
    """One long-lived container per session, with the workspace on a named volume."""

    def __init__(self, session_id: str, image: str, memory: str = "2g", env: Optional[dict] = None):
        self.session_id = session_id
        self.image = image
        self.memory = memory
        self.env = env or {}
        self.name = f"autodev-sandbox-{session_id}"
        self.volume = f"autodev-workspace-{session_id}"
        self._container = None
        self._lock = asyncio.Lock()

    def _client(self):
        import docker

        return docker.from_env()

    def _start_sync(self):
        import docker

        client = self._client()
        try:
            container = client.containers.get(self.name)
            if container.status != "running":
                container.start()
        except docker.errors.NotFound:
            container = client.containers.run(
                self.image,
                command=["sleep", "infinity"],
                name=self.name,
                detach=True,
                init=True,
                working_dir=WORKDIR,
                environment=self.env,
                volumes={self.volume: {"bind": WORKDIR, "mode": "rw"}},
                mem_limit=self.memory,
                shm_size="1g",
                labels={"autodev.session": self.session_id},
            )
        return container

    async def start(self) -> None:
        async with self._lock:
            if self._container is None:
                self._container = await asyncio.to_thread(self._start_sync)

    def _exec_sync(self, command: str, cwd: str, timeout: int, env: Optional[dict]) -> tuple[int, str]:
        wrapped = ["timeout", "-s", "KILL", str(timeout), "bash", "-lc", command]
        result = self._container.exec_run(wrapped, workdir=cwd, environment=env or {}, demux=False)
        output = (result.output or b"").decode("utf-8", errors="replace")
        code = result.exit_code if result.exit_code is not None else -1
        if code == 137:
            output += f"\n[command killed after {timeout}s timeout]"
        return code, output

    async def exec(
        self, command: str, cwd: Optional[str] = None, timeout: int = 180, env: Optional[dict] = None
    ) -> tuple[int, str]:
        await self.start()
        workdir = resolve(cwd) if cwd else WORKDIR
        code, out = await asyncio.to_thread(self._exec_sync, command, workdir, timeout, env)
        if cwd and code in (126, 127) and "chdir to cwd" in out:
            return 1, f"Working directory does not exist: {workdir}"
        return code, out

    def _read_sync(self, path: str) -> bytes:
        import docker

        try:
            stream, _ = self._container.get_archive(path)
        except docker.errors.NotFound:
            raise FileNotFoundError(path)
        buf = io.BytesIO(b"".join(stream))
        with tarfile.open(fileobj=buf) as tar:
            member = tar.next()
            if member is None or not member.isfile():
                raise IsADirectoryError(path)
            return tar.extractfile(member).read()

    async def read_file(self, path: str) -> bytes:
        await self.start()
        return await asyncio.to_thread(self._read_sync, resolve(path))

    def _write_sync(self, path: str, content: bytes) -> None:
        directory, name = posixpath.split(path)
        self._container.exec_run(["mkdir", "-p", directory])
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            info = tarfile.TarInfo(name)
            info.size = len(content)
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(content))
        buf.seek(0)
        self._container.put_archive(directory, buf.read())

    async def write_file(self, path: str, content: bytes) -> None:
        await self.start()
        await asyncio.to_thread(self._write_sync, resolve(path), content)

    def _remove_sync(self) -> None:
        import docker

        client = self._client()
        try:
            client.containers.get(self.name).remove(force=True)
        except docker.errors.NotFound:
            pass
        try:
            client.volumes.get(self.volume).remove(force=True)
        except docker.errors.NotFound:
            pass

    async def remove(self) -> None:
        self._container = None
        await asyncio.to_thread(self._remove_sync)


def quote(value: str) -> str:
    return shlex.quote(value)
