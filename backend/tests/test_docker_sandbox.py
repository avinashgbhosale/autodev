import shutil
import subprocess
import uuid

import pytest

from app.github import GitHubClient
from app.sandbox import DockerSandbox
from app.tools import ToolContext, browser, edit_file, read_file, shell, write_file

IMAGE = "autodev-sandbox:latest"


def _image_available() -> bool:
    if not shutil.which("docker"):
        return False
    return subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode == 0


pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(not _image_available(), reason="sandbox image is not built"),
]


@pytest.fixture
async def ctx(tmp_path):
    sid = "test" + uuid.uuid4().hex[:8]
    sandbox = DockerSandbox(sid, IMAGE)
    await sandbox.start()
    try:
        yield ToolContext(sid, sandbox, GitHubClient(""), str(tmp_path))
    finally:
        await sandbox.remove()


async def test_shell_and_files(ctx):
    result = await shell(ctx, "pwd && python3 --version && node --version && git --version")
    assert result.ok and result.output.splitlines()[1] == "/workspace"

    assert (await write_file(ctx, "pkg/mod.py", "print('héllo')\n")).ok
    assert (await edit_file(ctx, "pkg/mod.py", "héllo", "world")).ok
    assert "print('world')" in (await read_file(ctx, "pkg/mod.py")).output
    assert (await shell(ctx, "python3 mod.py", cwd="pkg")).output == "exit code: 0\nworld"

    assert not (await read_file(ctx, "missing.txt")).ok
    assert not (await read_file(ctx, "pkg")).ok
    missing_dir = await shell(ctx, "ls", cwd="nowhere")
    assert not missing_dir.ok and "does not exist" in missing_dir.output

    slow = await shell(ctx, "sleep 30", timeout=1)
    assert not slow.ok and "timeout" in slow.output

    env = await shell(ctx, "echo [$GIT_TOKEN]")
    assert env.output.endswith("[]")


async def test_workspace_survives_container_restart(ctx):
    await write_file(ctx, "keep.txt", "kept")
    subprocess.run(["docker", "rm", "-f", ctx.sandbox.name], capture_output=True, check=True)
    again = DockerSandbox(ctx.sandbox.session_id, IMAGE)
    ctx.sandbox = again
    assert (await read_file(ctx, "keep.txt")).output.strip().endswith("kept")


async def test_browser_navigates_clicks_and_types(ctx, tmp_path):
    page = (
        "<html><head><title>Demo</title></head><body><h1>Hello page</h1>"
        "<input id=q placeholder='Name'>"
        "<button onclick=\"document.getElementById('out').innerText='Hi '+document.getElementById('q').value\">Greet</button>"
        "<p id=out></p><a href='/other.html'>Other</a></body></html>"
    )
    await write_file(ctx, "site/index.html", page)
    await write_file(ctx, "site/other.html", "<title>Other</title><p>second page</p>")
    await shell(ctx, "nohup python3 -m http.server 8123 > /tmp/http.log 2>&1 &", cwd="site")

    first = await browser(ctx, "goto", url="http://localhost:8123/")
    assert first.ok, first.output
    assert first.extra["title"] == "Demo" and "Hello page" in first.output
    assert "[1] <input> Name" in first.output and "[2] <button> Greet" in first.output
    shot = tmp_path / "screenshots" / ctx.session_id / first.extra["screenshot"]
    assert shot.read_bytes().startswith(b"\x89PNG")

    assert (await browser(ctx, "type", element_id=1, text="Ada")).ok
    clicked = await browser(ctx, "click", element_id=2)
    assert "Hi Ada" in clicked.output

    other = await browser(ctx, "click", element_id=3)
    assert other.extra["url"].endswith("/other.html") and "second page" in other.output
    back = await browser(ctx, "back")
    assert back.extra["title"] == "Demo"

    bad = await browser(ctx, "click", element_id=99)
    assert not bad.ok and "No element 99" in bad.output
    unreachable = await browser(ctx, "goto", url="http://localhost:1/")
    assert not unreachable.ok
