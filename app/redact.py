"""Credential redaction for everything that leaves the process: API, SSE,
exports and logs.

IPTV credentials often sit in the URL *path* (/live/USER/PASS/1.ts), so a URL
is reduced to scheme://host:port/***.
"""
from __future__ import annotations

import logging
import re
import urllib.parse
from typing import Any

MASK = "***"

_URL_RE = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]{0,20}:(?://|\\/\\/)[^\s\"'<>]+")
# (Repetitions are bounded so hostile input cannot cause slow matching.)
# Scheme-less host/path, e.g. host.tv:8080/live/USER/PASS/1.ts
_BARE_URL_RE = re.compile(
    r"(?<![\w/@.\-])(?:[^\s/@\"'<>]{1,200}@)?((?:[\w\-]{1,63}\.){1,10}[A-Za-z0-9\-]{2,63}(?::\d{1,5})?)/[^\s\"'<>]+")
_KV_RE = re.compile(
    r"\b(user(?:name)?|pass(?:word|wd)?|pwd|token|access_token|auth|authorization|"
    r"api_?key|key|secret|mac|sid|session|signature|sig)(\s*=\s*)[^\s&\"'<>]+", re.I)
_MAC_RE = re.compile(r"(?<![0-9A-Fa-f:\-])(?:[0-9A-Fa-f]{2}[:\-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:\-])")


def redact_url(url: str) -> str:
    """Keep only scheme, host and port of a URL."""
    try:
        p = urllib.parse.urlsplit(url)
        host, port = p.hostname or "", p.port
    except ValueError:
        return MASK
    if ":" in host:
        host = f"[{host}]"
    base = f"{p.scheme}://{host}" + (f":{port}" if port else "")
    if p.path in ("", "/") and not p.query and not p.fragment:
        return base + p.path
    return f"{base}/{MASK}"


def redact_text(text: str) -> str:
    text = _URL_RE.sub(lambda m: redact_url(m.group(0).replace("\\/", "/")), text)
    text = _BARE_URL_RE.sub(
        lambda m: m.group(0) if m.group(0).endswith(f"/{MASK}") else f"{m.group(1)}/{MASK}", text)
    text = _KV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{MASK}", text)
    return _MAC_RE.sub("**:**:**:**:**:**", text)


def sanitize(obj: Any) -> Any:
    """Return a copy of a JSON-like structure with every string redacted."""
    if isinstance(obj, str):
        return redact_text(obj)
    if isinstance(obj, dict):
        out: dict = {}
        for k, v in obj.items():
            key, val = sanitize(k), sanitize(v)
            if key in out and isinstance(val, int) and isinstance(out[key], int):
                val += out[key]              # counters whose keys became equal
            out[key] = val
        return out
    if isinstance(obj, (list, tuple)):
        return [sanitize(v) for v in obj]
    return obj


class RedactingFormatter(logging.Formatter):
    """Wraps another formatter; also covers exception tracebacks."""
    def __init__(self, inner: logging.Formatter):
        super().__init__()
        self._inner = inner

    def format(self, record: logging.LogRecord) -> str:
        return redact_text(self._inner.format(record))


def install_log_redaction(*logger_names: str) -> None:
    for name in logger_names:
        for h in logging.getLogger(name).handlers:
            if not isinstance(h.formatter, RedactingFormatter):
                h.setFormatter(RedactingFormatter(h.formatter or logging.Formatter()))
