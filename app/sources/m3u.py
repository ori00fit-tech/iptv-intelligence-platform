"""Adapters for M3U/M3U8 sources. They call the existing, stable parser and
SSRF-protected fetcher; they do not reimplement either."""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional

from ..models import Channel
from ..parsers.m3u import parse_m3u_text

if TYPE_CHECKING:
    from ..config import Config


class M3UFileAdapter:
    kind = "m3u"

    def limits(self) -> str:
        return "Parses an M3U/M3U8 playlist you paste or upload. No network access."

    def parse(self, text: str) -> list[Channel]:
        return parse_m3u_text(text)

    async def load(self, ref: str, cfg: "Optional[Config]" = None) -> list[Channel]:
        return self.parse(ref)


class M3UUrlAdapter:
    kind = "m3u_url"

    def limits(self) -> str:
        return "Fetches an authorized M3U URL with SSRF protection, then parses it."

    async def load(self, ref: str, cfg: "Config") -> list[Channel]:
        from ..service import fetch_playlist            # lazy: avoids an import cycle
        return parse_m3u_text(await fetch_playlist(cfg, ref))
