"""Encrypted backups.

A backup holds the sources, channels and results, never the paired devices, so
restoring one cannot bring a revoked device back. The database copy inside is
built, checked and re-encrypted in memory: no readable copy touches the disk.
"""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Any, Optional

from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from .crypto import Cipher, VaultError

MAGIC = b"IPTVBAK1\n"
MIN_PASSPHRASE = 10
_SCRYPT = {"n": 2 ** 17, "r": 8, "p": 1}         # about 128 MiB per guess


class BackupError(Exception):
    """The message is safe to show."""


def _passphrase_cipher(passphrase: str, salt: bytes) -> Cipher:
    return Cipher(Scrypt(salt=salt, length=32, **_SCRYPT).derive(passphrase.encode("utf-8")))


def encrypt_backup(database: bytes, *, passphrase: Optional[str] = None,
                   device_key: Optional[Cipher] = None) -> bytes:
    """Protect with a passphrase (portable) or this computer's key (automatic
    safety copies)."""
    header: dict[str, Any] = {"created_at": int(time.time())}
    if passphrase is not None:
        if len(passphrase) < MIN_PASSPHRASE:
            raise BackupError(f"Use a passphrase of at least {MIN_PASSPHRASE} characters.")
        salt = secrets.token_bytes(16)
        cipher = _passphrase_cipher(passphrase, salt)
        header.update(mode="passphrase", salt=salt.hex())
    elif device_key is not None:
        cipher = device_key
        header["mode"] = "device-key"
    else:
        raise ValueError("a passphrase or a device key is required")
    head = MAGIC + json.dumps(header).encode() + b"\n"
    return head + cipher.encrypt(database, head)


def decrypt_backup(blob: bytes, *, passphrase: Optional[str] = None,
                   device_key: Optional[Cipher] = None) -> bytes:
    end = blob.find(b"\n", len(MAGIC), len(MAGIC) + 1024)
    try:
        if not blob.startswith(MAGIC) or end < 0:
            raise ValueError
        header = json.loads(blob[len(MAGIC):end])
        mode, salt = header["mode"], bytes.fromhex(header.get("salt", ""))
    except (ValueError, KeyError, TypeError, AttributeError):
        raise BackupError("This is not an IPTV Intelligence backup.") from None
    if mode == "passphrase":
        if not passphrase:
            raise BackupError("This backup needs its passphrase.")
        cipher = _passphrase_cipher(passphrase, salt)
    elif mode == "device-key" and device_key is not None:
        cipher = device_key
    else:
        raise BackupError("This backup cannot be opened here.")
    try:
        return cipher.decrypt(blob[end + 1:], blob[:end + 1])
    except VaultError:
        raise BackupError(
            "Wrong passphrase, or the backup file is damaged." if mode == "passphrase" else
            "This safety copy was made with another computer's key, or is damaged.") from None


def open_database(data: bytes) -> sqlite3.Connection:
    """Load a decrypted backup in memory and check that it is sound."""
    if not data.startswith(b"SQLite format 3\0"):
        raise BackupError("The database inside this backup is damaged.")
    conn = sqlite3.connect(":memory:", check_same_thread=False)
    try:
        conn.deserialize(data)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA trusted_schema=OFF")
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError
        return conn
    except sqlite3.Error:
        conn.close()
        raise BackupError("The database inside this backup is damaged.") from None


def write_private(path: Path, data: bytes) -> None:
    """Create a new owner-only file. An existing file is never replaced."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_BINARY", 0), 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def safety_path(folder: Path, reason: str) -> Path:
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return folder / f"{reason}-{stamp}-{secrets.token_hex(2)}.iptvbak"
