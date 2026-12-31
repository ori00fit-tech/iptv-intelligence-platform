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
from app.sources import DirectStreamAdapter, M3UFileAdapter, M3UUrlAdapter
from app.sources.direct import _name_from_url
from tests.test_channels import m3u

CFG = load_config()
PLAYLIST = m3u(("BBC News", "http://h.test/bbc.m3u8"),
               ("beIN 1", "http://h.test/bein.m3u8"), group="News")


@pytest.fixture()
def db(tmp_path):
    return DB(tmp_path / "s.db", Cipher(b"\x05" * 32))


def test_registry_only_holds_authorized_kinds():
    assert set(sources.kinds()) == {"m3u", "m3u_url", "direct"}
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


def test_direct_adapter_makes_one_channel_without_network(monkeypatch):
    # fetch_text is the only network entry point in app.sources; it must not run.
    from app.net import safe_fetch
    monkeypatch.setattr(safe_fetch, "fetch_text",
                        lambda *a, **k: pytest.fail("direct import fetched the network"))
    url = "http://h.test/live/USER77/PASS77/sport1.m3u8"
    chans = asyncio.run(DirectStreamAdapter().load(url))
    assert len(chans) == 1 and chans[0].url == url
    assert chans[0].name == "sport1"                      # from the path, not the credentials


@pytest.mark.parametrize("url,name", [
    ("http://h.test/live/U/P/BeIN%20Sports%201.ts", "BeIN Sports 1"),
    ("https://h.test/stream?token=SECRET77", "stream"),   # query/token never in the name
    ("http://1.2.3.4:8080/", "1.2.3.4"),
])
def test_direct_name_comes_from_path_only(url, name):
    assert _name_from_url(url) == name
    assert "SECRET77" not in _name_from_url(url)


def test_import_stream_route_stores_encrypted_and_redacted(client):
    from app.main import db
    secret = "http://h.test/live/USER77/PASS77/one.ts"
    r = client.post("/api/sources/import_stream", data={"label": "Direct", "url": secret})
    assert r.status_code == 200, r.text
    assert r.json()["channels_total"] == 1 and r.json()["direct_stream"] is True
    assert "PASS77" not in r.text
    sid = r.json()["source_id"]
    assert db.get_source(sid)["kind"] == "direct"
    assert "PASS77" not in client.get(f"/api/sources/{sid}/channels").text
    assert "PASS77" not in client.get("/api/dashboard").text
    client.delete(f"/api/sources/{sid}")


def test_import_stream_rejects_non_http(client):
    for bad in ("file:///etc/passwd", "rtmp://h.test/live", "ftp://h.test/x"):
        r = client.post("/api/sources/import_stream", data={"label": "x", "url": bad})
        assert r.status_code == 400 and "http/https" in r.json()["detail"]


def test_adapters_declare_limits():
    for kind in sources.kinds():
        assert sources.require(kind).limits()            # non-empty one-liner


def test_direct_stream_import_from_the_ui(live):
    import json
    import subprocess

    from tests.test_security_web import HAS_PLAYWRIGHT, NODE
    if not HAS_PLAYWRIGHT:
        pytest.skip("needs node + playwright")
    app = live()                                          # no network: direct import never fetches
    script = """
const {chromium} = require('playwright');
(async () => {
  const [base, pin] = process.argv.slice(1);
  const b = await chromium.launch(); const errors = [];
  const p = await (await b.newContext()).newPage();
  p.on('pageerror', e => errors.push(e.message));
  await p.goto(base); await p.fill('[name=pin]', pin); await p.click('button');
  await p.waitForSelector('[data-tab=import]'); await p.click('[data-tab=import]');
  await p.fill('#streamForm [name=label]', 'My Stream');
  await p.fill('#streamForm [name=url]', 'https://h.test/live/USER77/PASS77/one.m3u8');
  await p.click('#streamForm button');
  await p.waitForFunction(() => /Imported 1 channels/.test(
    document.querySelector('#toast') && document.querySelector('#toast').textContent || ''));
  const leak = (await p.content()).includes('PASS77');
  console.log(JSON.stringify({leak, errors})); await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
    r = subprocess.run([NODE, "-e", script, app.base, app.pin()],
                       capture_output=True, text=True, timeout=50)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["leak"] is False and out["errors"] == []
