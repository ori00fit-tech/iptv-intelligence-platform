"""Extended M3U / M3U8 playlist parser.

Parses playlists you own or are authorized to use. Pure text parsing — no
network access happens here.
"""
from __future__ import annotations

import re
from pathlib import Path

from ..models import Channel

_ATTR_RE = re.compile(r'([A-Za-z0-9_-]+)="(.*?)"')


def _parse_extinf(line: str) -> tuple[dict[str, str], str]:
    """Return (attributes, display_name) from an #EXTINF line."""
    # Format: #EXTINF:-1 tvg-id="x" tvg-logo="y" group-title="z",Display Name
    body = line[len("#EXTINF:"):]
    name = ""
    if "," in body:
        _, name = body.split(",", 1)
    attrs = {k.lower(): v for k, v in _ATTR_RE.findall(body)}
    return attrs, name.strip()


def parse_m3u_text(text: str) -> list[Channel]:
    channels: list[Channel] = []
    pending: dict[str, str] | None = None
    pending_name = ""
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.upper().startswith("#EXTINF:"):
            pending, pending_name = _parse_extinf(line)
            continue
        if line.startswith("#"):
            continue
        # This is a URL line
        attrs = pending or {}
        channels.append(
            Channel(
                name=pending_name or attrs.get("tvg-name", "") or line,
                url=line,
                tvg_id=attrs.get("tvg-id"),
                logo=attrs.get("tvg-logo"),
                group_title=attrs.get("group-title"),
                country=(attrs.get("tvg-country") or "").upper() or None,
                language=(attrs.get("tvg-language") or "") or None,
            )
        )
        pending, pending_name = None, ""
    return channels


def parse_m3u_file(path: str | Path) -> list[Channel]:
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    return parse_m3u_text(text)


def deduplicate(channels: list[Channel]) -> tuple[list[Channel], int]:
    """Remove channels with duplicate URLs. Returns (unique, removed_count)."""
    seen: set[str] = set()
    unique: list[Channel] = []
    for ch in channels:
        key = ch.url.strip()          # paths are case-sensitive
        if key in seen:
            continue
        seen.add(key)
        unique.append(ch)
    return unique, len(channels) - len(unique)
