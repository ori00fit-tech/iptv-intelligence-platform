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
-- Hides a source without touching it, its channels or its results.
CREATE TABLE IF NOT EXISTS archived_sources (
    source_id TEXT PRIMARY KEY,
    archived_at REAL NOT NULL,
    FOREIGN KEY(source_id) REFERENCES sources(id) ON DELETE CASCADE
);
-- A stored measurement is a historical record: it can never be edited.
CREATE TRIGGER IF NOT EXISTS runs_are_immutable BEFORE UPDATE ON runs
BEGIN SELECT RAISE(ABORT, 'benchmark results cannot be modified'); END;
"""

TRUSTED = "TRUSTED"
LEGACY_UNTRUSTED = "LEGACY_UNTRUSTED"

# Trust is derived when reading, from the method number inside each result, so
# old rows never need to be rewritten to be marked. v0.2.0 stored no number.
_IS_TRUSTED = ("COALESCE(CASE WHEN json_valid(result_json) "
               "THEN json_extract(result_json, '$.method') END, 0) >= 2")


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
            "INSERT INTO sources(id,label,kind,created_at,channels_total,meta_json)"
            " VALUES(?,?,?,?,?,?)",
            (sid, label, kind, time.time(), channels_total, json.dumps(meta)),
        )
        self._conn.commit()

    def list_sources(self, archived: bool = False) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT s.* FROM sources s LEFT JOIN archived_sources a ON a.source_id=s.id"
            f" WHERE a.source_id IS {'NOT' if archived else ''} NULL"
            " ORDER BY s.created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def get_source(self, sid: str, include_archived: bool = False) -> Optional[dict[str, Any]]:
        r = self._conn.execute(
            "SELECT s.*, a.archived_at FROM sources s"
            " LEFT JOIN archived_sources a ON a.source_id=s.id WHERE s.id=?", (sid,)).fetchone()
        if r is None or (r["archived_at"] is not None and not include_archived):
            return None
        return dict(r)

    def archive_source(self, sid: str) -> None:
        self._conn.execute("INSERT OR IGNORE INTO archived_sources VALUES(?,?)",
                           (sid, time.time()))
        self._conn.commit()

    def restore_source(self, sid: str) -> bool:
        cur = self._conn.execute("DELETE FROM archived_sources WHERE source_id=?", (sid,))
        self._conn.commit()
        return cur.rowcount > 0

    def delete_archived_source(self, sid: str) -> bool:
        """Permanently delete a source with its channels and results. Only an
        archived source qualifies, so this always takes two separate steps."""
        cur = self._conn.execute(
            "DELETE FROM sources WHERE id=? AND id IN (SELECT source_id FROM archived_sources)",
            (sid,))
        self._conn.commit()
        return cur.rowcount > 0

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

    def latest_run(self, sid: str, trusted: Optional[bool] = None) -> Optional[dict[str, Any]]:
        """Newest result; optionally only trusted, or only legacy, ones."""
        cond = {None: "", True: f" AND {_IS_TRUSTED}", False: f" AND NOT ({_IS_TRUSTED})"}[trusted]
        r = self._conn.execute(
            f"SELECT * FROM runs WHERE source_id=?{cond} ORDER BY created_at DESC, id DESC LIMIT 1",
            (sid,)).fetchone()
        if not r:
            return None
        d = dict(r)
        try:
            d["result"] = json.loads(d.pop("result_json") or "{}")
        except json.JSONDecodeError:
            d["result"] = {}
        return d

    def list_runs(self, sid: str, limit: int = 200, offset: int = 0) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            f"SELECT id,created_at,status,score,{_IS_TRUSTED} AS trusted FROM runs"
            " WHERE source_id=? ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (sid, limit, offset)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["trust"] = TRUSTED if d.pop("trusted") else LEGACY_UNTRUSTED
            out.append(d)
        return out

    def count_runs(self, sid: str) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM runs WHERE source_id=?", (sid,)).fetchone()[0]

    def close(self) -> None:
        self._conn.close()
