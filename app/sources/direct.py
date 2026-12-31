"""Adapter for a single direct stream URL. It records the address as one
channel; the stream is contacted only later, by the benchmark engine, through
the egress policy proxy. Nothing is fetched at import."""
from __future__ import annotations

from typing import TYPE_CHECKING, Optional
from urllib.parse import unquote, urlsplit

from ..models import Channel

if TYPE_CHECKING:
    from ..config import Config


def _name_from_url(url: str) -> str:
    """A display name from the path only, so a token in the query never shows."""
    parts = urlsplit(url)
    base = unquote(parts.path.rsplit("/", 1)[-1])
    if "." in base:
        base = base.rsplit(".", 1)[0]
    return base.strip() or (parts.hostname or "Stream")


class DirectStreamAdapter:
    kind = "direct"

    def limits(self) -> str:
        return "Records one authorized stream URL as a single channel. No network at import."

    async def load(self, ref: str, cfg: "Optional[Config]" = None) -> list[Channel]:
        url = ref.strip()
        return [Channel(name=_name_from_url(url), url=url)]
