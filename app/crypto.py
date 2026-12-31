"""Field encryption (AES-256-GCM) and the key file that lives outside both the
database and the project folder."""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import secrets
import sys
from pathlib import Path
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .redact import redact_text

PREFIX = "enc:v1:"
_KEY_HEADER = "iptv-intelligence-key-v1:"


class VaultError(Exception):
    """A key or encrypted value cannot be used. The message is safe to show."""


class Cipher:
    def __init__(self, key: bytes):
        if len(key) != 32:
            raise VaultError("The encryption key must be 32 bytes.")
        self._aes = AESGCM(key)
        self.key_id = hashlib.sha256(b"key-id:" + key).hexdigest()[:16]

    @classmethod
    def generate(cls) -> "Cipher":
        return cls(secrets.token_bytes(32))

    def encrypt(self, data: bytes, context: bytes) -> bytes:
        nonce = secrets.token_bytes(12)
        return nonce + self._aes.encrypt(nonce, data, context)

    def decrypt(self, blob: bytes, context: bytes) -> bytes:
        try:
            return self._aes.decrypt(blob[:12], blob[12:], context)
        except (InvalidTag, ValueError):
            raise VaultError("Encrypted data is damaged or belongs to another key.") from None

    # --- text fields. `context` ties a value to its place, so ciphertext moved
    # to another column or source does not decrypt. ---
    def seal(self, text: Optional[str], context: str) -> Optional[str]:
        if text is None:
            return None
        blob = self.encrypt(text.encode("utf-8", "surrogatepass"), context.encode())
        return PREFIX + base64.b64encode(blob).decode()

    def seal_if_sensitive(self, text: Optional[str], context: str) -> Optional[str]:
        """Names and labels are only encrypted when they contain credentials."""
        if text is None or not (text.startswith(PREFIX) or is_sensitive(text)):
            return text
        return self.seal(text, context)

    def open(self, text: Optional[str], context: str) -> Optional[str]:
        if text is None or not text.startswith(PREFIX):
            return text
        try:
            blob = base64.b64decode(text[len(PREFIX):], validate=True)
        except binascii.Error:
            raise VaultError("Encrypted data is damaged.") from None
        return self.decrypt(blob, context.encode()).decode("utf-8", "surrogatepass")

    # --- stored results: the envelope stays valid JSON and keeps the method
    # number readable, because trust is decided from it in SQL. ---
    def seal_result(self, text: Optional[str], context: str) -> Optional[str]:
        if text is None or not (is_sensitive(text) or '"sealed"' in text):
            return text
        envelope = {"sealed": self.seal(text, context)}
        try:
            method = json.loads(text).get("method")
        except (json.JSONDecodeError, AttributeError):
            method = None
        if isinstance(method, int):
            envelope["method"] = method
        return json.dumps(envelope)

    def open_result(self, text: Optional[str], context: str) -> Optional[str]:
        if text is None or not text.startswith('{"sealed"'):
            return text
        return self.open(json.loads(text)["sealed"], context)


def is_sensitive(text: str) -> bool:
    return redact_text(text) != text


def default_key_path() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config")
    return base / "iptv-intelligence" / "secret.key"


def load_key(path: Path) -> Cipher:
    try:
        text = path.read_text(encoding="ascii").strip()
        if not text.startswith(_KEY_HEADER):
            raise ValueError
        return Cipher(base64.b64decode(text[len(_KEY_HEADER):], validate=True))
    except (ValueError, binascii.Error):         # includes UnicodeDecodeError
        raise VaultError(f"The key file {path} is damaged.") from None


def create_key(path: Path) -> Cipher:
    """Never overwrites an existing file."""
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    key = secrets.token_bytes(32)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(_KEY_HEADER + base64.b64encode(key).decode() + "\n")
        f.flush()
        os.fsync(f.fileno())
    return Cipher(key)
