"""Device pairing and sessions.

A random one-time PIN is printed on the computer running the app. Entering it
pairs one device and immediately replaces the PIN, so every device needs its
own. Only a SHA-256 hash of each session token is stored; sessions expire and
can be revoked one by one.
"""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
from typing import Any, Callable, Optional

COOKIE_NAME = "iptv_session"
PIN_DIGITS = 8
_MAX_TRACKED_IPS = 1000

_SCHEMA = """
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    token_hash TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL,
    last_seen REAL NOT NULL,
    expires_at REAL NOT NULL,
    revoked_at REAL
);
"""


class LockedOut(Exception):
    """Too many wrong PINs from this address."""


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8", "replace")).hexdigest()


class AuthManager:
    def __init__(self, conn: sqlite3.Connection, *, session_days: float = 30,
                 idle_days: float = 7, max_failures: int = 5,
                 lockout_seconds: float = 900, rotate_after_failures: int = 30,
                 announce: Callable[[str], None] = lambda pin: None,
                 clock: Callable[[], float] = time.time):
        self._conn = conn
        self._session_s = session_days * 86400
        self._idle_s = idle_days * 86400
        self._max_failures = max_failures
        self._lockout_s = lockout_seconds
        self._rotate_after = rotate_after_failures
        self.announce = announce
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, list[float]] = {}
        self._failures_for_pin = 0
        conn.executescript(_SCHEMA)
        conn.commit()
        self.current_pin = ""
        self._new_pin(announce=False)

    def _new_pin(self, announce: bool = True) -> None:
        self.current_pin = f"{secrets.randbelow(10 ** PIN_DIGITS):0{PIN_DIGITS}d}"
        self._failures_for_pin = 0
        if announce:
            self.announce(self.current_pin)

    def pair(self, pin: str, device_name: str, ip: str) -> str:
        """Return a new session token, or '' for a wrong PIN."""
        with self._lock:
            now = self._clock()
            recent = [t for t in self._failures.get(ip, []) if now - t < self._lockout_s]
            if len(recent) >= self._max_failures:
                raise LockedOut
            if not hmac.compare_digest(pin.strip().encode(), self.current_pin.encode()):
                if len(self._failures) >= _MAX_TRACKED_IPS:
                    self._failures.pop(next(iter(self._failures)))
                self._failures[ip] = recent + [now]
                self._failures_for_pin += 1
                # Guessing spread over many addresses never gets far on one PIN.
                if self._failures_for_pin >= self._rotate_after:
                    self._new_pin()
                return ""
            self._failures.pop(ip, None)
            token = secrets.token_urlsafe(32)
            self._conn.execute(
                "INSERT INTO devices(id,name,token_hash,created_at,last_seen,expires_at)"
                " VALUES(?,?,?,?,?,?)",
                (secrets.token_hex(6), device_name.strip()[:60] or "Unnamed device",
                 _hash(token), now, now, now + self._session_s))
            self._conn.commit()
            self._new_pin()
            return token

    def device_for(self, token: Optional[str]) -> Optional[str]:
        """Device id for a live session token, else None."""
        if not token:
            return None
        now = self._clock()
        row = self._conn.execute(
            "SELECT id,last_seen,expires_at,revoked_at FROM devices WHERE token_hash=?",
            (_hash(token),)).fetchone()
        if (row is None or row["revoked_at"] is not None or now >= row["expires_at"]
                or now - row["last_seen"] >= self._idle_s):
            return None
        if now - row["last_seen"] > 60:
            self._conn.execute("UPDATE devices SET last_seen=? WHERE id=?", (now, row["id"]))
            self._conn.commit()
        return row["id"]

    def list_devices(self) -> list[dict[str, Any]]:
        now = self._clock()
        rows = self._conn.execute(
            "SELECT id,name,created_at,last_seen,expires_at FROM devices"
            " WHERE revoked_at IS NULL AND expires_at>? AND last_seen>?"
            " ORDER BY created_at DESC", (now, now - self._idle_s)).fetchall()
        return [dict(r) for r in rows]

    def revoke(self, device_id: str) -> bool:
        cur = self._conn.execute(
            "UPDATE devices SET revoked_at=? WHERE id=? AND revoked_at IS NULL",
            (self._clock(), device_id))
        self._conn.commit()
        return cur.rowcount > 0

    def revoke_all(self) -> int:
        cur = self._conn.execute(
            "UPDATE devices SET revoked_at=? WHERE revoked_at IS NULL", (self._clock(),))
        self._conn.commit()
        return cur.rowcount
