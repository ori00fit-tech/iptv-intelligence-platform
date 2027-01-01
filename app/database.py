"""SQLite persistence.

Channel URLs are always encrypted, and so is any other text that contains
credentials. A database written by an older version is converted when opened:
an encrypted safety copy is written and proven restorable first, and the whole
conversion is one transaction that is checked before it is committed."""
from __future__ import annotations

import json
import logging
import sqlite3
import time
from pathlib import Path
from typing import Any, Iterator, Optional

from . import backup
from .config import restrict_to_owner
from .crypto import PREFIX, Cipher, VaultError
from .redact import redact_text, sanitize

logger = logging.getLogger("iptv_intelligence")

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
    group_title TEXT, logo TEXT, tvg_id TEXT,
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
-- Channels that a playlist update no longer contains: hidden, never deleted.
CREATE TABLE IF NOT EXISTS removed_channels (
    channel_id INTEGER PRIMARY KEY,
    removed_at REAL NOT NULL,
    FOREIGN KEY(channel_id) REFERENCES channels(id) ON DELETE CASCADE
);
-- Which channel each measurement of a result belongs to; NULL when unknown.
CREATE TABLE IF NOT EXISTS run_channels (
    run_id INTEGER NOT NULL,
    position INTEGER NOT NULL,           -- index in the result's "probes"
    channel_id INTEGER,
    PRIMARY KEY(run_id, position),
    FOREIGN KEY(run_id) REFERENCES runs(id) ON DELETE CASCADE,
    FOREIGN KEY(channel_id) REFERENCES channels(id) ON DELETE CASCADE
);
CREATE TABLE IF NOT EXISTS favorite_channels (
    channel_id INTEGER PRIMARY KEY,
    added_at REAL NOT NULL,
    FOREIGN KEY(channel_id) REFERENCES channels(id) ON DELETE CASCADE
);
-- The user's answer whether two names mean the same channel, a < b.
CREATE TABLE IF NOT EXISTS name_decisions (
    a TEXT NOT NULL,
    b TEXT NOT NULL,
    same INTEGER NOT NULL,
    PRIMARY KEY(a, b)
);
-- Channels the user took out of the group their name puts them in.
CREATE TABLE IF NOT EXISTS separate_channels (
    channel_id INTEGER PRIMARY KEY,
    FOREIGN KEY(channel_id) REFERENCES channels(id) ON DELETE CASCADE
);
-- Results of chosen channels only. They never decide a source's score.
CREATE TABLE IF NOT EXISTS partial_runs (
    run_id INTEGER PRIMARY KEY,
    about TEXT NOT NULL,                 -- which channels, for display
    FOREIGN KEY(run_id) REFERENCES runs(id) ON DELETE CASCADE
);
-- Results that tested enough channels of a kind, without leaving any out of the draw.
CREATE TABLE IF NOT EXISTS run_groups (
    run_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    PRIMARY KEY(run_id, kind),
    FOREIGN KEY(run_id) REFERENCES runs(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS run_channels_by_channel ON run_channels(channel_id);
CREATE INDEX IF NOT EXISTS channels_by_source ON channels(source_id);
CREATE TABLE IF NOT EXISTS vault (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""

# A stored measurement is a historical record: it can never be edited. The one
# exception is encrypting it in place, which must decrypt to identical bytes.
_IMMUTABLE_RUNS = """
CREATE TRIGGER IF NOT EXISTS runs_are_immutable BEFORE UPDATE ON runs
BEGIN SELECT RAISE(ABORT, 'benchmark results cannot be modified'); END
"""

# Tables and columns that belong in a backup, parents first.
_CONTENT = {
    "sources": ("id", "label", "kind", "created_at", "channels_total", "meta_json"),
    "channels": ("id", "source_id", "name", "url", "category", "country", "language",
                 "group_title", "logo", "tvg_id"),
    "runs": ("id", "source_id", "created_at", "status", "score", "result_json"),
    "archived_sources": ("source_id", "archived_at"),
    "removed_channels": ("channel_id", "removed_at"),
    "run_channels": ("run_id", "position", "channel_id"),
    "favorite_channels": ("channel_id", "added_at"),
    "name_decisions": ("a", "b", "same"),
    "separate_channels": ("channel_id",),
    "partial_runs": ("run_id", "about"),
    "run_groups": ("run_id", "kind"),
}


def _convert(cipher: Cipher, table: str, row: dict[str, Any], *, seal: bool) -> dict[str, Any]:
    """Encrypt or decrypt the sensitive columns of one row."""
    out = dict(row)
    sid = row.get("id") if table == "sources" else row.get("source_id")
    for col, value in row.items():
        if value is None or not isinstance(value, str):
            continue
        ctx = f"{table}.{col}|{sid}"
        if (table, col) == ("channels", "url"):
            out[col] = cipher.seal(value, ctx) if seal else cipher.open(value, ctx)
        elif (table, col) == ("runs", "result_json"):
            out[col] = cipher.seal_result(value, ctx) if seal else cipher.open_result(value, ctx)
        elif col in ("label", "meta_json", "name", "category", "country", "language",
                     "group_title", "logo", "tvg_id"):
            out[col] = cipher.seal_if_sensitive(value, ctx) if seal else cipher.open(value, ctx)
    return out


def _rows(conn: sqlite3.Connection, table: str) -> list[dict[str, Any]]:
    """All content columns of a table; columns an old version lacks are skipped."""
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
    cols = [c for c in _CONTENT[table] if c in have]
    if not cols:
        return []
    return [dict(zip(cols, r)) for r in
            conn.execute(f"SELECT {','.join(cols)} FROM {table} ORDER BY rowid")]


def _insert(conn: sqlite3.Connection, table: str, rows: list[dict[str, Any]]) -> None:
    if rows:
        cols = list(rows[0])
        conn.executemany(f"INSERT INTO {table}({','.join(cols)})"
                         f" VALUES({','.join('?' * len(cols))})",
                         [tuple(r[c] for c in cols) for r in rows])


def _empty_database() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.executescript(_SCHEMA)
    conn.execute(_IMMUTABLE_RUNS)
    return conn


def restorable_content(data: bytes) -> dict[str, list[dict[str, Any]]]:
    """Rows of a decrypted backup. Only known tables and columns are taken, so
    nothing else in the file (triggers, views) can reach the live database."""
    conn = backup.open_database(data)
    try:
        content = {t: _rows(conn, t) for t in _CONTENT}
        trial = _empty_database()                 # enforces keys and constraints
        try:
            for t, rows in content.items():
                _insert(trial, t, rows)
        finally:
            trial.close()
        return content
    except sqlite3.Error:
        raise backup.BackupError("The database inside this backup is not usable.") from None
    finally:
        conn.close()

TRUSTED = "TRUSTED"
LEGACY_UNTRUSTED = "LEGACY_UNTRUSTED"

# Trust is derived when reading, from the method number inside each result, so
# old rows never need to be rewritten to be marked. v0.2.0 stored no number.
_IS_TRUSTED = ("COALESCE(CASE WHEN json_valid(result_json) "
               "THEN json_extract(result_json, '$.method') END, 0) >= 2")


class DB:
    def __init__(self, path: str | Path, cipher: Cipher):
        self.path = str(path)
        self.cipher = cipher
        self.backup_dir = Path(path).parent / "backups"
        self._conn = sqlite3.connect(self.path, check_same_thread=False)
        restrict_to_owner(Path(self.path))
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys=ON")
        # Overwrite freed space, so replaced plaintext does not linger in the file.
        self._conn.execute("PRAGMA secure_delete=ON")
        self._conn.execute("PRAGMA temp_store=MEMORY")
        try:
            self._conn.executescript(_SCHEMA)
            self._check_key()
            # False while every row is still exactly as an older version wrote it.
            self._converted = self._vault("runs_checked") is not None
            self._encrypt_existing()
            self._link_old_runs()
            self._scrub()
        except BaseException:
            self._conn.close()
            raise

    def _add_new_columns(self) -> None:
        """Add columns that `CREATE TABLE IF NOT EXISTS` cannot add to a database
        made by an older version. Only the channels logo/tvg_id text columns need
        this; existing rows get NULL, which the parser fills on the next import.
        Called inside the encryption transaction so a failed upgrade rolls it back
        too, and the live schema matches the snapshot schema; the caller commits."""
        have = {r[1] for r in self._conn.execute("PRAGMA table_info(channels)")}
        for col in ("logo", "tvg_id"):
            if col not in have:
                self._conn.execute(f"ALTER TABLE channels ADD COLUMN {col} TEXT")

    @staticmethod
    def needs_existing_key(path: str | Path) -> bool:
        """True if this database already holds data under some key."""
        if not Path(path).exists():
            return False
        conn = sqlite3.connect(str(path))
        try:
            return conn.execute("SELECT 1 FROM vault WHERE name='key_id'").fetchone() is not None
        except sqlite3.OperationalError:          # no such table: an older version
            return False
        finally:
            conn.close()

    # --- encryption ---
    def _vault(self, name: str) -> Optional[str]:
        r = self._conn.execute("SELECT value FROM vault WHERE name=?", (name,)).fetchone()
        return r[0] if r else None

    def _check_key(self) -> None:
        known = self._vault("key_id")
        if known is None:
            self._conn.execute("INSERT INTO vault VALUES('key_id',?)", (self.cipher.key_id,))
            self._conn.commit()
        elif known != self.cipher.key_id:
            raise VaultError("This database was encrypted with a different key file.")

    def _read(self, table: str, row: dict[str, Any]) -> dict[str, Any]:
        """The original values of a stored row. Rows known to be plaintext are
        returned as they are, even if their text looks like ciphertext."""
        url = row.get("url")
        if not self._converted or (url is not None and not str(url).startswith(PREFIX)):
            return row
        return _convert(self.cipher, table, row, seal=False)

    def _all(self, table: str) -> list[dict[str, Any]]:
        return [self._read(table, r) for r in _rows(self._conn, table)]

    def _scrub(self) -> None:
        """Remove replaced data from free pages and the write-ahead log. Retried
        at the next start if it was interrupted or another process blocked it."""
        if self._vault("scrub_pending") is None:
            return
        self._conn.execute("VACUUM")
        if self._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:
            logger.warning("Close other programs using the database, then restart to finish "
                           "removing old unencrypted data.")
            return
        self._conn.execute("DELETE FROM vault WHERE name='scrub_pending'")
        self._conn.commit()

    def _plaintext_rows(self) -> dict[str, list[tuple[dict[str, Any], dict[str, Any]]]]:
        """(stored, encrypted) pairs for every row that still needs encrypting."""
        checked = int(self._vault("runs_checked") or 0)
        todo = {}
        for table in ("sources", "channels", "runs"):
            pairs = []
            for row in _rows(self._conn, table):
                if table == "runs" and row["id"] <= checked:
                    continue
                if self._read(table, row) != row:
                    continue                      # already encrypted
                sealed = _convert(self.cipher, table, row, seal=True)
                if sealed != row:
                    pairs.append((row, sealed))
            todo[table] = pairs
        return todo

    def _encrypt_existing(self) -> None:
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")           # no other process can write now
        try:
            # Add new columns inside this transaction: on a failed upgrade they
            # roll back with everything else, and meanwhile the live schema
            # matches the snapshot schema the safety copy is verified against.
            self._add_new_columns()
            todo = self._plaintext_rows()
            total = sum(map(len, todo.values()))
            if total:
                copy = self._write_safety_copy("before-encryption")
                conn.execute("DROP TRIGGER IF EXISTS runs_are_immutable")
                for table, pairs in todo.items():
                    for old, new in pairs:
                        cols = [c for c in new if new[c] != old[c]]
                        conn.execute(
                            f"UPDATE {table} SET {','.join(c + '=?' for c in cols)} WHERE id=?",
                            (*[new[c] for c in cols], old["id"]))
                self._converted = True
                conn.execute("INSERT OR REPLACE INTO vault VALUES('scrub_pending','1')")
                for table, pairs in todo.items():
                    after = {r["id"]: r for r in self._all(table)}
                    if any(after[old["id"]] != old for old, _ in pairs):
                        raise VaultError("Encryption check failed. Nothing was changed.")
            conn.execute("INSERT OR REPLACE INTO vault VALUES('runs_checked',"
                         "(SELECT COALESCE(MAX(id),0) FROM runs))")
            conn.execute(_IMMUTABLE_RUNS)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        self._converted = True
        if total:
            logger.info("encrypted %d stored records; safety copy: %s", total, copy.name)

    # --- which channel was measured ---
    def _missing_links(self) -> list[tuple[int, int, Optional[int]]]:
        """Links for results written by v0.2.1, which stored only names. A name
        counts only if one channel of the source, and one probe, carries it."""
        rows = self._conn.execute(
            f"SELECT id,source_id,result_json FROM runs WHERE {_IS_TRUSTED} AND NOT EXISTS"
            " (SELECT 1 FROM run_channels WHERE run_id=runs.id) ORDER BY source_id").fetchall()
        links: list[tuple[int, int, Optional[int]]] = []
        sid, ids = None, {}
        for row in rows:
            if row["source_id"] != sid:
                sid, ids = row["source_id"], {}
                for c in self.get_channels(sid, include_removed=True):
                    name = redact_text(c["name"] or "")   # results hold redacted names
                    ids[name] = None if name in ids else c["id"]
            result = json.loads(_convert(self.cipher, "runs", dict(row), seal=False)["result_json"])
            names = [p.get("name") if isinstance(p, dict) else None
                     for p in result.get("probes") or []]
            links += [(row["id"], i, ids.get(n) if n and names.count(n) == 1 else None)
                      for i, n in enumerate(names)]
        return links

    def _link_old_runs(self) -> None:
        """Done once, before any playlist update can change the names."""
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            links = self._missing_links()
            if links:
                self._write_safety_copy("before-0.3")
                conn.executemany("INSERT INTO run_channels VALUES(?,?,?)", links)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise

    # --- backups ---
    def snapshot(self) -> bytes:
        """The whole content, decrypted, as an in-memory SQLite image."""
        mem = _empty_database()
        try:
            for table in _CONTENT:
                _insert(mem, table, self._all(table))
            mem.commit()
            return mem.serialize()
        finally:
            mem.close()

    def _write_safety_copy(self, reason: str) -> Path:
        """Write a copy under this computer's key, then prove it restores."""
        path = backup.safety_path(self.backup_dir, reason)
        backup.write_private(path, backup.encrypt_backup(
            self.snapshot(), device_key=self.cipher))
        content = restorable_content(backup.decrypt_backup(
            path.read_bytes(), device_key=self.cipher))
        for table in _CONTENT:
            if content[table] != self._all(table):
                raise backup.BackupError("The safety copy could not be verified. Nothing was changed.")
        return path

    def replace_content(self, content: dict[str, list[dict[str, Any]]]) -> Path:
        """Replace everything except paired devices, in one transaction, after
        saving the current content. Returns the safety copy's path."""
        conn = self._conn
        conn.execute("BEGIN IMMEDIATE")
        try:
            copy = self._write_safety_copy("before-restore")
            for table in reversed(_CONTENT):
                conn.execute(f"DELETE FROM {table}")
            for table, rows in content.items():
                _insert(conn, table, [_convert(self.cipher, table, r, seal=True) for r in rows])
                if self._all(table) != rows:
                    raise backup.BackupError("The restored data did not verify. Nothing was changed.")
            conn.execute("INSERT OR REPLACE INTO vault VALUES('runs_checked',"
                         "(SELECT COALESCE(MAX(id),0) FROM runs))")
            conn.execute("INSERT OR REPLACE INTO vault VALUES('scrub_pending','1')")
            # A backup made by an older version has no links yet.
            conn.executemany("INSERT INTO run_channels VALUES(?,?,?)", self._missing_links())
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        self._scrub()
        return copy

    @property
    def connection(self) -> sqlite3.Connection:
        return self._conn

    # --- sources ---
    def add_source(self, sid: str, label: str, kind: str,
                   channels_total: int, meta: dict[str, Any]) -> None:
        _insert(self._conn, "sources", [_convert(self.cipher, "sources", {
            "id": sid, "label": label, "kind": kind, "created_at": time.time(),
            "channels_total": channels_total,
            "meta_json": json.dumps(meta, ensure_ascii=False)}, seal=True)])
        self._conn.commit()

    def list_sources(self, archived: bool = False) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT s.* FROM sources s LEFT JOIN archived_sources a ON a.source_id=s.id"
            f" WHERE a.source_id IS {'NOT' if archived else ''} NULL"
            " ORDER BY s.created_at DESC").fetchall()
        return [_convert(self.cipher, "sources", dict(r), seal=False) for r in rows]

    def get_source(self, sid: str, include_archived: bool = False) -> Optional[dict[str, Any]]:
        r = self._conn.execute(
            "SELECT s.*, a.archived_at FROM sources s"
            " LEFT JOIN archived_sources a ON a.source_id=s.id WHERE s.id=?", (sid,)).fetchone()
        if r is None or (r["archived_at"] is not None and not include_archived):
            return None
        return _convert(self.cipher, "sources", dict(r), seal=False)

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
        cols = _CONTENT["channels"][2:]
        _insert(self._conn, "channels", [
            _convert(self.cipher, "channels",
                     {"source_id": sid, **{k: c.get(k) for k in cols}}, seal=True)
            for c in channels])
        self._conn.commit()

    def get_channels(self, sid: str, include_removed: bool = False,
                     urls: bool = True) -> list[dict[str, Any]]:
        """`urls=False` leaves the addresses out, which spares decrypting them."""
        cols = ",".join("c." + k for k in _CONTENT["channels"] if urls or k != "url")
        rows = self._conn.execute(
            f"SELECT {cols}, r.channel_id IS NOT NULL AS removed FROM channels c"
            " LEFT JOIN removed_channels r ON r.channel_id=c.id WHERE c.source_id=?"
            + ("" if include_removed else " AND r.channel_id IS NULL") + " ORDER BY c.id",
            (sid,)).fetchall()
        out = [_convert(self.cipher, "channels", dict(r), seal=False) for r in rows]
        for c in out:
            del c["source_id"]
            if not include_removed:
                del c["removed"]
        return out

    def channel_names(self, sid: str) -> list[tuple[int, str, str]]:
        """(id, name, group title) of the current channels, as plain tuples:
        this is read for all sources at once."""
        return [(cid, self.cipher.open(name, f"channels.name|{sid}") or "",
                 self.cipher.open(title, f"channels.group_title|{sid}") or "")
                for cid, name, title in self._conn.execute(
                    "SELECT id,name,group_title FROM channels WHERE source_id=?"
                    " AND id NOT IN (SELECT channel_id FROM removed_channels) ORDER BY id", (sid,))]

    def channels_by_id(self, sid: str, ids: list[int]) -> dict[int, dict[str, Any]]:
        """Complete channels, addresses included. Only for making a playlist."""
        rows = self._conn.execute(
            "SELECT * FROM channels WHERE source_id=? AND id IN (SELECT value FROM json_each(?))",
            (sid, json.dumps(ids))).fetchall()
        return {r["id"]: _convert(self.cipher, "channels", dict(r), seal=False) for r in rows}

    def update_channels(self, sid: str, old: list[dict[str, Any]], new: list[dict[str, Any]],
                        ids: list[Optional[int]], meta: dict[str, Any]) -> dict[str, int]:
        """Replace a source's playlist. `ids` says which old channel each new one
        continues. Channels that are gone are hidden, and results stay as they
        are. The state before is saved first."""
        conn, cols = self._conn, _CONTENT["channels"][2:]
        before = {c["id"]: c for c in old}
        count = {"added": 0, "changed": 0, "removed": 0, "kept": 0}
        conn.execute("BEGIN IMMEDIATE")
        try:
            self._write_safety_copy("before-update")
            for c, cid in zip(new, ids):
                row = {"source_id": sid, **{k: c.get(k) for k in cols}}
                if cid is None:
                    count["added"] += 1
                    _insert(conn, "channels", [_convert(self.cipher, "channels", row, seal=True)])
                    continue
                count["kept"] += 1
                diff = [k for k in cols if row[k] != before[cid][k]]
                if diff:
                    count["changed"] += 1
                    sealed = _convert(self.cipher, "channels", row, seal=True)
                    conn.execute(f"UPDATE channels SET {','.join(k + '=?' for k in diff)}"
                                 " WHERE id=? AND source_id=?",
                                 (*[sealed[k] for k in diff], cid, sid))
                if before[cid]["removed"]:
                    conn.execute("DELETE FROM removed_channels WHERE channel_id=?", (cid,))
            used = set(ids)
            gone = [i for i, c in before.items() if not c["removed"] and i not in used]
            count["removed"] = len(gone)
            conn.executemany("INSERT INTO removed_channels VALUES(?,?)",
                             [(i, time.time()) for i in gone])
            source = _convert(self.cipher, "sources", {
                "id": sid, "meta_json": json.dumps(meta, ensure_ascii=False)}, seal=True)
            conn.execute("UPDATE sources SET channels_total=?, meta_json=? WHERE id=?",
                         (len(new), source["meta_json"], sid))
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return count

    def has_channel(self, sid: str, channel_id: int) -> bool:
        return self._conn.execute("SELECT 1 FROM channels WHERE id=? AND source_id=?",
                                  (channel_id, sid)).fetchone() is not None

    def set_favorite(self, sid: str, channel_id: int, on: bool) -> bool:
        """False if the source has no such channel."""
        if not self.has_channel(sid, channel_id):
            return False
        if on:
            self._conn.execute("INSERT OR IGNORE INTO favorite_channels VALUES(?,?)",
                               (channel_id, time.time()))
        else:
            self._conn.execute("DELETE FROM favorite_channels WHERE channel_id=?", (channel_id,))
        self._conn.commit()
        return True

    def decide_names(self, a: str, b: str, same: Optional[bool]) -> None:
        """Store an answer for a pair of names, or forget it with None."""
        self._conn.execute("DELETE FROM name_decisions WHERE a=? AND b=?", (a, b))
        if same is not None:
            self._conn.execute("INSERT INTO name_decisions VALUES(?,?,?)", (a, b, int(same)))
        self._conn.commit()

    def name_decisions(self) -> dict[tuple[str, str], bool]:
        return {(a, b): bool(same) for a, b, same in
                self._conn.execute("SELECT a,b,same FROM name_decisions ORDER BY a,b")}

    def set_separate(self, sid: str, channel_id: int, on: bool) -> bool:
        """False if the source has no such channel."""
        if not self.has_channel(sid, channel_id):
            return False
        self._conn.execute("INSERT OR IGNORE INTO separate_channels VALUES(?)" if on else
                           "DELETE FROM separate_channels WHERE channel_id=?", (channel_id,))
        self._conn.commit()
        return True

    def separate_ids(self) -> set[int]:
        return {r[0] for r in self._conn.execute("SELECT channel_id FROM separate_channels")}

    def favorite_ids(self, sid: str) -> set[int]:
        return {r[0] for r in self._conn.execute(
            "SELECT f.channel_id FROM favorite_channels f JOIN channels c ON c.id=f.channel_id"
            " WHERE c.source_id=?", (sid,))}

    def tried_ids(self, sid: str) -> set[int]:
        """Channels that appear in any reliable result, whatever the outcome."""
        return {r[0] for r in self._conn.execute(
            "SELECT DISTINCT l.channel_id FROM runs r JOIN run_channels l ON l.run_id=r.id"
            " WHERE r.source_id=? AND l.channel_id IS NOT NULL", (sid,))}

    # --- runs ---
    def add_run(self, sid: str, status: str, score: Optional[float],
                result: dict[str, Any], *, about: Optional[str] = None,
                groups: tuple[str, ...] = ()) -> int:
        """`about` marks a result of chosen channels only; `groups` are the kinds
        of channels that this result can judge."""
        cur = self._conn.execute(
            "INSERT INTO runs(source_id,created_at,status,score,result_json)"
            " VALUES(?,?,?,?,?)",
            # New results never hold credentials; seal_result is a second line.
            (sid, time.time(), status, score, self.cipher.seal_result(
                json.dumps(sanitize(result)), f"runs.result_json|{sid}")),
        )
        run_id = int(cur.lastrowid)
        self._conn.executemany("INSERT INTO run_channels VALUES(?,?,?)", [
            (run_id, i, p.get("channel_id")) for i, p in enumerate(result.get("probes") or [])])
        if about is not None:
            self._conn.execute("INSERT INTO partial_runs VALUES(?,?)", (run_id, about))
        self._conn.executemany("INSERT INTO run_groups VALUES(?,?)", [(run_id, g) for g in groups])
        self._conn.commit()
        return run_id

    def latest_run(self, sid: str, trusted: Optional[bool] = None) -> Optional[dict[str, Any]]:
        """Newest result of the whole source; optionally only trusted, or only
        legacy, ones."""
        cond = {None: "", True: f" AND {_IS_TRUSTED}", False: f" AND NOT ({_IS_TRUSTED})"}[trusted]
        r = self._conn.execute(
            f"SELECT * FROM runs WHERE source_id=?{cond}"
            " AND id NOT IN (SELECT run_id FROM partial_runs)"
            " ORDER BY created_at DESC, id DESC LIMIT 1", (sid,)).fetchone()
        return self._opened(r)

    def latest_group_run(self, sid: str, kind: str) -> Optional[dict[str, Any]]:
        """Newest result that can judge one kind of channel."""
        return self._opened(self._conn.execute(
            "SELECT r.* FROM runs r JOIN run_groups g ON g.run_id=r.id"
            " WHERE r.source_id=? AND g.kind=? ORDER BY r.created_at DESC, r.id DESC LIMIT 1",
            (sid, kind)).fetchone())

    def _opened(self, r: Optional[sqlite3.Row]) -> Optional[dict[str, Any]]:
        if not r:
            return None
        d = _convert(self.cipher, "runs", dict(r), seal=False)
        try:
            d["result"] = json.loads(d.pop("result_json") or "{}")
        except json.JSONDecodeError:
            d["result"] = {}
        return d

    def channel_tests(self, sid: str, since: float, channel_id: Optional[int] = None) -> Iterator[tuple[float, int, dict[str, Any]]]:
        """(time, channel id, measurement) for each test known to belong to a
        channel. Channels this app refused to contact were not tested."""
        links: dict[int, list[tuple[int, int]]] = {}
        for run_id, position, cid in self._conn.execute(
                "SELECT l.run_id,l.position,l.channel_id FROM run_channels l"
                " JOIN runs r ON r.id=l.run_id WHERE r.source_id=? AND r.created_at>=?"
                " AND l.channel_id IS NOT NULL AND (? IS NULL OR l.channel_id=?)",
                (sid, since, channel_id, channel_id)):
            links.setdefault(run_id, []).append((position, cid))
        for run_id, where in links.items():
            run = self._opened(self._conn.execute(
                "SELECT * FROM runs WHERE id=?", (run_id,)).fetchone())
            probes = run["result"].get("probes") or [] if run else []
            for i, cid in where:
                if i < len(probes) and probes[i].get("status") != "NOT_TESTED":
                    yield run["created_at"], cid, probes[i]

    def last_tested(self, sid: str) -> dict[int, float]:
        """When each channel was last tested, whatever the outcome."""
        return dict(self._conn.execute(
            "SELECT l.channel_id, MAX(r.created_at) FROM runs r JOIN run_channels l"
            " ON l.run_id=r.id WHERE r.source_id=? AND l.channel_id IS NOT NULL"
            " GROUP BY l.channel_id", (sid,)).fetchall())

    def list_runs(self, sid: str, limit: int = 200, offset: int = 0) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            f"SELECT id,created_at,status,score,{_IS_TRUSTED} AS trusted,"
            " (SELECT about FROM partial_runs WHERE run_id=runs.id) AS about FROM runs"
            " WHERE source_id=? ORDER BY created_at DESC, id DESC LIMIT ? OFFSET ?",
            (sid, limit, offset)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["trust"] = TRUSTED if d.pop("trusted") else LEGACY_UNTRUSTED
            out.append(d)
        return out

    def get_run(self, sid: str, run_id: int) -> Optional[dict[str, Any]]:
        r = self._conn.execute(
            f"SELECT *,{_IS_TRUSTED} AS trusted FROM runs WHERE id=? AND source_id=?",
            (run_id, sid)).fetchone()
        if not r:
            return None
        d = _convert(self.cipher, "runs", dict(r), seal=False)
        d["trust"] = TRUSTED if d.pop("trusted") else LEGACY_UNTRUSTED
        try:
            d["result"] = json.loads(d.pop("result_json") or "{}")
        except json.JSONDecodeError:
            d["result"] = {}
        return d

    def count_runs(self, sid: str) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM runs WHERE source_id=?", (sid,)).fetchone()[0]

    def close(self) -> None:
        self._conn.close()
