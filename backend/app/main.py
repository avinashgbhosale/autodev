import asyncio
import os
import re
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .agent import AgentManager
from .config import Settings
from .github import GitHubClient, GitHubError, parse_repo
from .llm import LLMClient
from .store import Store


class NewSession(BaseModel):
    prompt: str = Field(min_length=1, max_length=20_000)
    repo: Optional[str] = None


class NewMessage(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)


def create_app(manager: Optional[AgentManager] = None) -> FastAPI:
    if manager is None:
        settings = Settings()
        manager = AgentManager(
            settings,
            Store(os.path.join(settings.data_dir, "autodev.db")),
            LLMClient(settings.llm_base_url, settings.llm_api_key, settings.llm_model),
            GitHubClient(settings.github_token),
        )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        yield
        await manager.shutdown()

    app = FastAPI(title="Autodev", lifespan=lifespan)
    app.state.manager = manager
    store = manager.store

    def require(session_id: str) -> dict:
        session = store.get_session(session_id)
        if session is None:
            raise HTTPException(404, "Session not found")
        return session

    @app.get("/api/config")
    def config():
        s = manager.settings
        return {
            "model": s.llm_model,
            "llm_configured": bool(s.llm_api_key),
            "github_configured": manager.github.configured,
        }

    @app.get("/api/sessions")
    def list_sessions():
        return store.list_sessions()

    @app.post("/api/sessions", status_code=201)
    async def new_session(body: NewSession):
        repo = (body.repo or "").strip() or None
        if repo:
            try:
                repo = "/".join(parse_repo(repo))
            except GitHubError as exc:
                raise HTTPException(422, str(exc))
        return manager.create_session(body.prompt.strip(), repo)

    @app.get("/api/sessions/{session_id}")
    def get_session(session_id: str):
        return require(session_id)

    @app.get("/api/sessions/{session_id}/events")
    def get_events(session_id: str, after: int = 0):
        require(session_id)
        return store.events_after(session_id, after)

    @app.post("/api/sessions/{session_id}/messages", status_code=202)
    async def post_message(session_id: str, body: NewMessage):
        require(session_id)
        manager.send_message(session_id, body.text.strip())
        return {"ok": True}

    @app.post("/api/sessions/{session_id}/stop")
    async def stop_session(session_id: str):
        require(session_id)
        await manager.stop(session_id)
        return require(session_id)

    @app.delete("/api/sessions/{session_id}", status_code=204)
    async def delete_session(session_id: str):
        require(session_id)
        await manager.delete(session_id)

    @app.get("/api/sessions/{session_id}/screenshots/{name}")
    def screenshot(session_id: str, name: str):
        if not re.fullmatch(r"[\w.-]+\.png", name) or not re.fullmatch(r"\w+", session_id):
            raise HTTPException(404, "Not found")
        path = os.path.join(manager.settings.data_dir, "screenshots", session_id, name)
        if not os.path.isfile(path):
            raise HTTPException(404, "Not found")
        return FileResponse(path, media_type="image/png")

    @app.websocket("/api/sessions/{session_id}/ws")
    async def stream(ws: WebSocket, session_id: str, after: int = 0):
        if store.get_session(session_id) is None:
            await ws.close(code=4404)
            return
        await ws.accept()
        queue = manager.subscribe(session_id)
        last = after
        try:
            for event in store.events_after(session_id, after):
                await ws.send_json(event)
                last = event["seq"]
            while True:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=25)
                except asyncio.TimeoutError:
                    await ws.send_json({"type": "ping"})
                    continue
                if event["seq"] > last:
                    await ws.send_json(event)
                    last = event["seq"]
        except (WebSocketDisconnect, RuntimeError):
            pass
        finally:
            manager.unsubscribe(session_id, queue)

    return app


