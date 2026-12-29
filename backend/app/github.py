import re
from typing import Optional

import httpx

REPO_RE = re.compile(r"^(?:https?://github\.com/|git@github\.com:)?([\w.-]+)/([\w.-]+?)(?:\.git)?/?$")


class GitHubError(Exception):
    pass


def parse_repo(value: str) -> tuple[str, str]:
    match = REPO_RE.match(value.strip())
    if not match:
        raise GitHubError(f"'{value}' is not a GitHub repository. Use owner/name or a github.com URL.")
    return match.group(1), match.group(2)


class GitHubClient:
    def __init__(self, token: str, api_url: str = "https://api.github.com"):
        self.token = token
        self.api_url = api_url
        self._transport: Optional[httpx.AsyncBaseTransport] = None

    @property
    def configured(self) -> bool:
        return bool(self.token)

    def git_env(self) -> dict:
        """Environment for a single git command; the token never lands in the repo config."""
        if not self.token:
            return {"GIT_TERMINAL_PROMPT": "0"}
        return {"GIT_ASKPASS": "/usr/local/bin/git-askpass", "GIT_TOKEN": self.token, "GIT_TERMINAL_PROMPT": "0"}

    async def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        if not self.token:
            raise GitHubError("No GitHub token is configured. Set GITHUB_TOKEN in .env and restart.")
        headers = {
            "Authorization": f"Bearer {self.token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        async with httpx.AsyncClient(timeout=30, transport=self._transport) as client:
            try:
                return await client.request(method, f"{self.api_url}{path}", headers=headers, **kwargs)
            except httpx.HTTPError as exc:
                raise GitHubError(f"GitHub request failed: {exc}") from exc

    async def default_branch(self, owner: str, name: str) -> str:
        resp = await self._request("GET", f"/repos/{owner}/{name}")
        if resp.status_code != 200:
            raise GitHubError(f"Cannot read {owner}/{name}: HTTP {resp.status_code} {_message(resp)}")
        return resp.json()["default_branch"]

    async def create_pull_request(
        self, owner: str, name: str, title: str, body: str, head: str, base: Optional[str]
    ) -> dict:
        if not base:
            base = await self.default_branch(owner, name)
        resp = await self._request(
            "POST",
            f"/repos/{owner}/{name}/pulls",
            json={"title": title, "body": body, "head": head, "base": base},
        )
        if resp.status_code != 201:
            raise GitHubError(f"Pull request was not created: HTTP {resp.status_code} {_message(resp)}")
        data = resp.json()
        return {"number": data["number"], "url": data["html_url"]}


def _message(resp: httpx.Response) -> str:
    try:
        data = resp.json()
    except ValueError:
        return resp.text[:300]
    parts = [str(data.get("message", ""))]
    for err in data.get("errors") or []:
        parts.append(str(err.get("message") or err) if isinstance(err, dict) else str(err))
    return "; ".join(p for p in parts if p)
