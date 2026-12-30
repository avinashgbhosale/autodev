import httpx
import pytest

from app.github import GitHubClient, GitHubError, parse_repo

from conftest import tool_call, wait_idle


@pytest.mark.parametrize(
    "value",
    ["octo/repo", "https://github.com/octo/repo", "https://github.com/octo/repo.git", "git@github.com:octo/repo.git"],
)
def test_parse_repo_accepts_common_forms(value):
    assert parse_repo(value) == ("octo", "repo")


@pytest.mark.parametrize("value", ["repo", "https://gitlab.com/a/b", "a/b/c", "a b/c; rm -rf /"])
def test_parse_repo_rejects_other_input(value):
    with pytest.raises(GitHubError):
        parse_repo(value)


def results(manager, sid):
    return [e["data"] for e in manager.store.events_after(sid) if e["type"] == "tool_result"]


async def test_push_and_pr_without_token_explain_the_fix(make_manager):
    manager = make_manager(
        [
            tool_call("git_push", repo_dir=".", branch="feature"),
            tool_call("create_pull_request", repo="octo/repo", title="t", head="feature"),
            {"role": "assistant", "content": "ok"},
        ]
    )
    session = manager.create_session("x")
    await wait_idle(manager, session["id"])
    push, pr = results(manager, session["id"])
    assert not push["ok"] and "GITHUB_TOKEN" in push["output"]
    assert not pr["ok"] and "GITHUB_TOKEN" in pr["output"]


async def test_token_reaches_git_only_through_the_command_env(make_manager):
    manager = make_manager(
        [
            tool_call("shell", command="git init -q repo && echo \"token=[$GIT_TOKEN]\""),
            tool_call("git_push", repo_dir="repo", branch="main"),
            {"role": "assistant", "content": "ok"},
        ],
        github_token="s3cret",
    )
    session = manager.create_session("x")
    await wait_idle(manager, session["id"])
    shell, push = results(manager, session["id"])
    assert "token=[]" in shell["output"]
    envs = manager.test_sandboxes[session["id"]].envs
    assert envs[0] == {} and envs[1]["GIT_TOKEN"] == "s3cret"
    assert "s3cret" not in push["output"]
    assert "s3cret" not in str(manager.test_llm.calls)


async def test_create_pull_request_uses_default_branch_and_returns_url(make_manager):
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path, request.content.decode()))
        if request.method == "GET":
            return httpx.Response(200, json={"default_branch": "trunk"})
        return httpx.Response(201, json={"number": 7, "html_url": "https://github.com/octo/repo/pull/7"})

    manager = make_manager(
        [
            tool_call("create_pull_request", repo="octo/repo", title="Fix", head="fix", body="b"),
            {"role": "assistant", "content": "ok"},
        ],
        github_token="tok",
    )
    manager.github._transport = httpx.MockTransport(handler)
    session = manager.create_session("x")
    await wait_idle(manager, session["id"])
    (pr,) = results(manager, session["id"])
    assert pr["ok"] and pr["pr_url"] == "https://github.com/octo/repo/pull/7"
    assert seen[0][:2] == ("GET", "/repos/octo/repo")
    assert seen[1][:2] == ("POST", "/repos/octo/repo/pulls") and '"base":"trunk"' in seen[1][2].replace(" ", "")


async def test_github_error_message_is_passed_on():
    client = GitHubClient("tok")
    client._transport = httpx.MockTransport(
        lambda r: httpx.Response(422, json={"message": "Validation Failed", "errors": [{"message": "No commits between main and fix"}]})
    )
    with pytest.raises(GitHubError, match="No commits between main and fix"):
        await client.create_pull_request("o", "r", "t", "", "fix", "main")
