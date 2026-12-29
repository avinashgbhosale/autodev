import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app

from conftest import tool_call, wait_idle


@pytest.fixture
async def client(make_manager):
    manager = make_manager([tool_call("shell", command="echo hi"), {"role": "assistant", "content": "done"}])
    app = create_app(manager)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        c.manager = manager
        yield c


async def test_session_lifecycle(client):
    assert (await client.get("/api/config")).json()["github_configured"] is False
    resp = await client.post("/api/sessions", json={"prompt": "say hi", "repo": "https://github.com/octo/repo.git"})
    assert resp.status_code == 201
    session = resp.json()
    assert session["repo"] == "octo/repo" and session["title"] == "say hi"
    await wait_idle(client.manager, session["id"])

    events = (await client.get(f"/api/sessions/{session['id']}/events")).json()
    assert [e["seq"] for e in events] == list(range(1, len(events) + 1))
    assert events[0]["type"] == "user_message" and events[0]["data"]["text"] == "say hi"
    assert "octo/repo" in client.manager.test_llm.calls[0][1]["content"]
    later = (await client.get(f"/api/sessions/{session['id']}/events", params={"after": events[-2]["seq"]})).json()
    assert [e["seq"] for e in later] == [events[-1]["seq"]]

    assert (await client.post(f"/api/sessions/{session['id']}/messages", json={"text": "more"})).status_code == 202
    await wait_idle(client.manager, session["id"])
    assert len((await client.get("/api/sessions")).json()) == 1

    assert (await client.delete(f"/api/sessions/{session['id']}")).status_code == 204
    assert client.manager.test_sandboxes[session["id"]].removed
    assert (await client.get(f"/api/sessions/{session['id']}")).status_code == 404


async def test_validation(client):
    assert (await client.post("/api/sessions", json={"prompt": ""})).status_code == 422
    assert (await client.post("/api/sessions", json={"prompt": "x", "repo": "not a repo"})).status_code == 422
    assert (await client.post("/api/sessions/nope/messages", json={"text": "x"})).status_code == 404
    assert (await client.get("/api/sessions/abc/screenshots/..%2F..%2Fautodev.db")).status_code == 404


def test_websocket_replays_backlog_then_streams(make_manager):
    manager = make_manager([{"role": "assistant", "content": "hello"}])
    with TestClient(create_app(manager)) as http:
        sid = http.post("/api/sessions", json={"prompt": "hi"}).json()["id"]
        with http.websocket_connect(f"/api/sessions/{sid}/ws") as ws:
            seen = []
            while not (seen and seen[-1]["type"] == "status" and seen[-1]["data"]["status"] == "waiting"):
                seen.append(ws.receive_json())
        assert [e["type"] for e in seen] == ["user_message", "status", "assistant_message", "status"]
        assert [e["seq"] for e in seen] == [1, 2, 3, 4]
        with http.websocket_connect(f"/api/sessions/{sid}/ws?after=3") as ws:
            assert ws.receive_json()["seq"] == 4
