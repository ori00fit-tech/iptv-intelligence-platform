"""Source adapters: turn an authorized source reference into channels.

SCOPE AND SAFETY
----------------
These adapters handle stream sources you own or are authorized to test: M3U
playlists (text, file or URL) and direct stream URLs. No adapter may connect
to, authenticate against, or enumerate a third-party IPTV portal, nor validate
or activate a MAC / Stalker subscription. Such an adapter would change the
project's stated scope and needs a README scope change plus documented external
authorization before it could be added. The registry only accepts the
authorized kinds below, and a test pins that set.

The read-only URL health check (`app/net/health.py`) is NOT a source adapter:
it produces no channels, is not in this registry, and speaks no portal/Stalker
protocol. It only reports whether an authorized URL is reachable, so it does not
widen the adapter boundary stated here.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Protocol, runtime_checkable

from ..models import Channel

if TYPE_CHECKING:
    from ..config import Config

# The only source kinds this project connects to or reads.
AUTHORIZED_KINDS = ("m3u", "m3u_url", "direct")


@runtime_checkable
class SourceAdapter(Protocol):
    kind: str

    def limits(self) -> str:
        """One line on what the adapter does and does not do."""

    async def load(self, ref: str, cfg: "Config") -> list[Channel]:
        """Resolve a source reference to channels. May fetch over the network
        (SSRF-protected) for URL sources; never contacts a portal."""


_REGISTRY: dict[str, SourceAdapter] = {}


def register(adapter: SourceAdapter) -> SourceAdapter:
    if adapter.kind not in AUTHORIZED_KINDS:
        raise ValueError(f"unauthorized source kind: {adapter.kind!r}")
    _REGISTRY[adapter.kind] = adapter
    return adapter


def require(kind: str) -> SourceAdapter:
    try:
        return _REGISTRY[kind]
    except KeyError:
        raise ValueError(f"unknown source kind: {kind!r}") from None


def kinds() -> tuple[str, ...]:
    return tuple(sorted(_REGISTRY))
