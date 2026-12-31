"""A2.1 — Source adapter registry for authorized stream sources.

Proves the registry only holds authorized kinds, the M3U adapters delegate to
the existing parser/fetcher (no rewrite), the URL adapter keeps SSRF
protection, and importing through an adapter matches the old path exactly.
"""
import asyncio

import pytest

from app import sources
from app.config import load_config
from app.crypto import Cipher
from app.database import DB
from app.net.policy import NetworkPolicy, SSRFError
from app.parsers.m3u import parse_m3u_text
from app.service import import_playlist, import_source
from app.sources import M3UFileAdapter, M3UUrlAdapter
from tests.test_channels import m3u

CFG = load_config()
PLAYLIST = m3u(("BBC News", "http://h.test/bbc.m3u8"),
               ("beIN 1", "http://h.test/bein.m3u8"), group="News")


@pytest.fixture()
def db(tmp_path):
    return DB(tmp_path / "s.db", Cipher(b"\x05" * 32))


def test_registry_only_holds_authorized_kinds():
    assert set(sources.kinds()) == {"m3u", "m3u_url"}
    assert set(sources.kinds()) <= set(sources.AUTHORIZED_KINDS)
    # No portal/MAC adapter may be registered.
    assert "portal" not in sources.kinds() and "stalker" not in sources.kinds()


def test_register_rejects_an_unauthorized_kind():
    class PortalAdapter:
        kind = "portal"

        def limits(self): return "x"

        async def load(self, ref, cfg): return []

    with pytest.raises(ValueError, match="unauthorized source kind"):
        sources.register(PortalAdapter())
    assert "portal" not in sources.kinds()


def test_require_unknown_kind_raises():
    with pytest.raises(ValueError, match="unknown source kind"):
        sources.require("nope")


def test_m3u_file_adapter_delegates_to_the_parser():
    chans = asyncio.run(M3UFileAdapter().load(PLAYLIST))
    assert [c.name for c in chans] == [c.name for c in parse_m3u_text(PLAYLIST)]
    assert sources.require("m3u").kind == "m3u"


def test_m3u_url_adapter_fetches_then_parses(serve):
    srv = serve({"/list.m3u": (200, {"Content-Type": "application/x-mpegurl"},
                               PLAYLIST.encode())})
    cfg = load_config()
    cfg.network = NetworkPolicy.from_config(True, [f"127.0.0.1:{srv.port}"])
    chans = asyncio.run(M3UUrlAdapter().load(f"{srv.base}/list.m3u", cfg))
    assert [c.name for c in chans] == ["BBC News", "beIN 1"]
    assert srv.hits == ["/list.m3u"]


def test_m3u_url_adapter_keeps_ssrf_protection():
    cfg = load_config()                                  # default: private targets blocked
    with pytest.raises(SSRFError):
        asyncio.run(M3UUrlAdapter().load("http://127.0.0.1:9/x.m3u", cfg))


def test_import_source_matches_import_playlist(db, tmp_path):
    other = DB(tmp_path / "b.db", Cipher(b"\x05" * 32))
    old = import_playlist(db, "Home", PLAYLIST)
    new = asyncio.run(import_source(other, CFG, "Home", "m3u", PLAYLIST))
    for key in ("label", "channels_total", "duplicates_removed", "categories",
                "languages", "countries"):
        assert new[key] == old[key]
    assert new["source_id"] != old["source_id"]          # independent sources


def test_adapters_declare_limits():
    for kind in sources.kinds():
        assert sources.require(kind).limits()            # non-empty one-liner
