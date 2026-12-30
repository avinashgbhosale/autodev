import json
import os
import sqlite3
import threading
import time
import uuid
from typing import Any, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    status TEXT NOT NULL,
    repo TEXT,
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    messages TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS events (
    session_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    type TEXT NOT NULL,
    data TEXT NOT NULL,
    ts REAL NOT NULL,
    PRIMARY KEY (session_id, seq)
);
"""


class Store:
    def __init__(self, path: str):
        if path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.commit()

    def create_session(self, title: str, repo: Optional[str]) -> dict:
        sid = uuid.uuid4().hex[:12]
        now = time.time()
        with self._lock:
            self._db.execute(
                "INSERT INTO sessions (id, title, status, repo, created_at, updated_at) VALUES (?,?,?,?,?,?)",
                (sid, title, "idle", repo, now, now),
            )
            self._db.commit()
        return self.get_session(sid)

    def get_session(self, sid: str) -> Optional[dict]:
        with self._lock:
            row = self._db.execute(
                "SELECT id, title, status, repo, created_at, updated_at FROM sessions WHERE id=?", (sid,)
            ).fetchone()
        return dict(row) if row else None

    def list_sessions(self) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, title, status, repo, created_at, updated_at FROM sessions ORDER BY created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def set_status(self, sid: str, status: str) -> None:
        with self._lock:
            self._db.execute("UPDATE sessions SET status=?, updated_at=? WHERE id=?", (status, time.time(), sid))
            self._db.commit()

    def save_messages(self, sid: str, messages: list[dict]) -> None:
        with self._lock:
            self._db.execute(
                "UPDATE sessions SET messages=?, updated_at=? WHERE id=?", (json.dumps(messages), time.time(), sid)
            )
            self._db.commit()

    def load_messages(self, sid: str) -> list[dict]:
        with self._lock:
            row = self._db.execute("SELECT messages FROM sessions WHERE id=?", (sid,)).fetchone()
        return json.loads(row["messages"]) if row else []

    def delete_session(self, sid: str) -> None:
        with self._lock:
            self._db.execute("DELETE FROM events WHERE session_id=?", (sid,))
            self._db.execute("DELETE FROM sessions WHERE id=?", (sid,))
            self._db.commit()

    def add_event(self, sid: str, type_: str, data: dict[str, Any]) -> dict:
        now = time.time()
        with self._lock:
            row = self._db.execute(
                "SELECT COALESCE(MAX(seq), 0) + 1 AS n FROM events WHERE session_id=?", (sid,)
            ).fetchone()
            seq = row["n"]
            self._db.execute(
                "INSERT INTO events (session_id, seq, type, data, ts) VALUES (?,?,?,?,?)",
                (sid, seq, type_, json.dumps(data), now),
            )
            self._db.commit()
        return {"session_id": sid, "seq": seq, "type": type_, "data": data, "ts": now}

    def events_after(self, sid: str, after: int = 0) -> list[dict]:
        with self._lock:
            rows = self._db.execute(
                "SELECT session_id, seq, type, data, ts FROM events WHERE session_id=? AND seq>? ORDER BY seq",
                (sid, after),
            ).fetchall()
        return [
            {"session_id": r["session_id"], "seq": r["seq"], "type": r["type"], "data": json.loads(r["data"]), "ts": r["ts"]}
            for r in rows
        ]

    def interrupted_sessions(self) -> list[str]:
        with self._lock:
            rows = self._db.execute("SELECT id FROM sessions WHERE status='running'").fetchall()
        return [r["id"] for r in rows]
