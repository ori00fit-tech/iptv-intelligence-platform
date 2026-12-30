"""SQLite persistence.

NOTE: channel URLs are stored as imported, including any credentials in them,
because benchmarks need them. They are not encrypted yet; the file is readable
by its owner only, and every output path redacts them (see redact.py)."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

from .config import restrict_to_owner

_SCHEMA = """
CREATE TABLE IF NOT EXISTS sources (
    id TEXT PRIMARY KEY,
    label TEXT NOT NULL,
    kind TEXT NOT NULL,            -- 'm3u' | 'authorized_feed'
    created_at REAL NOT NULL,
    channels_total INTEGER DEFAULT 0,
    meta_json TEXT
);
CREATE TABLE IF NOT EXISTS channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL,
    name TEXT, url TEXT, category TEXT, country TEXT, language TEXT,
    group_title TEXT,
    FOREIGN KEY(source_id) REFERENCES sources(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL,
    created_at REAL NOT NULL,
    status TEXT,
    score REAL,
    result_json TEXT,
    FOREIGN KEY(source_id) REFERENCES sources(id) ON DELETE CASCADE
);
"""


class DB:
    def __init__(self, path: str | Path):
        self.path = str(path)
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        restrict_to_owner(Path(self.path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.executescript(_SCHEMA)
        self._conn.commit()

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    # --- sources ---
    def add_source(self, sid: str, label: str, kind: str,
                   channels_total: int, meta: dict[str, Any]) -> None:
        self._conn.execute(
            "INSERT OR REPLACE INTO sources(id,label,kind,created_at,channels_total,meta_json)"
            " VALUES(?,?,?,?,?,?)",
            (sid, label, kind, time.time(), channels_total, json.dumps(meta)),
        )
        self._conn.commit()

    def list_sources(self) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM sources ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def get_source(self, sid: str) -> Optional[dict[str, Any]]:
        r = self._conn.execute("SELECT * FROM sources WHERE id=?", (sid,)).fetchone()
        return dict(r) if r else None

    def delete_source(self, sid: str) -> None:
        self._conn.execute("DELETE FROM sources WHERE id=?", (sid,))
        self._conn.commit()

    # --- channels ---
    def add_channels(self, sid: str, channels: list[dict[str, Any]]) -> None:
        self._conn.execute("DELETE FROM channels WHERE source_id=?", (sid,))
        self._conn.executemany(
            "INSERT INTO channels(source_id,name,url,category,country,language,group_title)"
            " VALUES(?,?,?,?,?,?,?)",
            [(sid, c.get("name"), c.get("url"), c.get("category"),
              c.get("country"), c.get("language"), c.get("group_title"))
             for c in channels],
        )
        self._conn.commit()

    def get_channels(self, sid: str) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT name,url,category,country,language,group_title FROM channels"
            " WHERE source_id=?", (sid,)).fetchall()
        return [dict(r) for r in rows]

    # --- runs ---
    def add_run(self, sid: str, status: str, score: Optional[float],
                result: dict[str, Any]) -> int:
        cur = self._conn.execute(
            "INSERT INTO runs(source_id,created_at,status,score,result_json)"
            " VALUES(?,?,?,?,?)",
            (sid, time.time(), status, score, json.dumps(result)),
        )
        self._conn.commit()
        return int(cur.lastrowid)

    def latest_run(self, sid: str) -> Optional[dict[str, Any]]:
        r = self._conn.execute(
            "SELECT * FROM runs WHERE source_id=? ORDER BY created_at DESC LIMIT 1",
            (sid,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d["result"] = json.loads(d.pop("result_json") or "{}")
        return d

    def list_runs(self, sid: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id,created_at,status,score FROM runs WHERE source_id=?"
            " ORDER BY created_at DESC LIMIT ?", (sid, limit)).fetchall()
        return [dict(r) for r in rows]

    def all_latest_runs(self) -> list[dict[str, Any]]:
        out = []
        for s in self.list_sources():
            run = self.latest_run(s["id"])
            if run:
                out.append(run)
        return out

    def close(self) -> None:
        self._conn.close()
