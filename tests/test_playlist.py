"""The playlist of the best channels: the one output with real addresses."""
import json
import logging
import subprocess

import pytest

from app.config import load_config
from app.crypto import Cipher
from app.database import DB
from app.export import to_m3u
from app.parsers.m3u import parse_m3u_text
from app.selection import Selection
from app.service import (best_channels, best_playlist, build_and_store_result, channels_for,
                         chosen_for, import_playlist, list_versions)
from tests.test_channel_scores import PERFECT, failed
from tests.test_channels import good, m3u
from tests.test_security_web import HAS_PLAYWRIGHT, NODE

CFG = load_config()
SECRET = "http://{}.test/live/USER77/PASS77/{}.ts"


@pytest.fixture()
def db(tmp_path):
    return DB(tmp_path / "p.db", Cipher(b"\x07" * 32))


def add(db, label, probes, group="News"):
    """A source whose channels have been tested twice. probes: name -> probe or None."""
    sid = import_playlist(db, label, m3u(*[(n, SECRET.format(label, i)) for i, n in enumerate(probes)],
                                         group=group))["source_id"]
    for name, probe in probes.items():
        c = next(c for c in channels_for(db, sid) if c.name == name)
        for _ in range(2 if probe else 0):
            chosen = chosen_for(db, sid, Selection(channel_id=c.id))
            build_and_store_result(db, CFG, sid, [probe(c)], chosen)
    return sid


def perfect(c):
    return good(c, **PERFECT)


def weak(c):
    return good(c, **{**PERFECT, "rebuffer_ratio": 0.1})              # 60


def poor(c):
    return good(c, **{**PERFECT, "rebuffer_ratio": 0.1, "height": 240})   # 40


def picked(db, **kw):
    return [(c.name, c.url) for c in parse_m3u_text(best_playlist(db, CFG, **kw))]


def test_one_best_version_of_each_channel(db):
    a = add(db, "a", {"One HD": weak, "Two": perfect, "Untested": None, "Dead": failed, "12": perfect,
                      "Poor": poor})
    b = add(db, "b", {"One FHD": perfect, "Two Backup": weak, "AR| Two": weak})
    assert picked(db) == [("12", SECRET.format("a", 4)), ("AR| Two", SECRET.format("b", 2)),
                          ("One FHD", SECRET.format("b", 0)), ("Two", SECRET.format("a", 1))]
    assert [n for n, _ in picked(db, min_score=0)] == ["12", "AR| Two", "One FHD", "Poor", "Two"]
    assert [n for n, _ in picked(db, min_score=90)] == ["12", "One FHD", "Two"]
    # A favorite brings the best version of itself, not the one with the star.
    db.set_favorite(a, next(c.id for c in channels_for(db, a) if c.name == "One HD"), True)
    assert [n for n, _ in picked(db, favorites_only=True)] == ["One FHD"]
    # The user's own corrections count.
    pair = next(s["pair"] for g in list_versions(db, CFG)["groups"] for s in g["similar"])
    db.decide_names(*pair, True)
    assert [n for n, _ in picked(db)] == ["12", "One FHD", "Two"]
    one = next(c.id for c in channels_for(db, b) if c.name == "One FHD")
    db.set_separate(b, one, True)
    assert [n for n, _ in picked(db)] == ["12", "One FHD", "One HD", "Two"]
    db.archive_source(b)
    assert [n for n, _ in picked(db)] == ["12", "One HD", "Two"]


def test_file_format():
    def row(name="N", url="http://h.test/1", category="C"):
        return {"name": name, "url": url, "category": category}
    text = to_m3u([row('A "quoted"\nhttp://evil.test/x', category='X" tvg-id="y\r\n#EXTM3U'),
                   row("قناة\x00\x1b[2J"), row(name=None, category=None),
                   row(url="http://h.test/1\nhttp://evil.test/2"), row(url="file:///etc/passwd"), row(url=None)])
    lines = text.splitlines()
    assert lines[0] == "#EXTM3U" and len(lines) == 7
    assert lines[1].count('"') == 2 + 2 and lines[2] == "http://h.test/1"    # attribute, and the name
    assert [c.name for c in parse_m3u_text(text)][1] == "قناة [2J"
    assert not any(line.startswith("http://evil") for line in lines)


def test_only_with_confirmation_and_nowhere_else(client, caplog):
    from app.main import cfg, db
    caplog.set_level(logging.DEBUG)
    sid = add(db, "http", {"One": perfect})
    path = "/api/export/playlist"
    try:
        for body in ({}, {"confirm": False}, {"confirm": None}, {"confirm": True, "min_score": 101}):
            r = client.post(path, json=body)
            assert r.status_code == 422 and "PASS77" not in r.text
        r = client.get(path)
        assert r.json() == {"channels": 1, "sources": ["http"]}
        r = client.post(path, json={"confirm": True})
        assert r.status_code == 200 and SECRET.format("http", 0) in r.text
        assert r.headers["cache-control"] == "no-store" and "attachment" in r.headers["content-disposition"]
        assert client.get("/api/export?format=json").text.count("PASS77") == 0
        cookies = dict(client.cookies)
        client.cookies.clear()
        assert client.post(path, json={"confirm": True}).status_code == 401
        client.cookies.update(cookies)
        assert client.post(path, json={"confirm": True}, headers={"Origin": "http://evil.test"}
                           ).status_code == 403
    finally:
        client.delete(f"/api/sources/{sid}")
    assert "PASS77" not in caplog.text
    for f in cfg.db_path.parent.rglob("*"):
        assert not f.is_file() or b"PASS77" not in f.read_bytes(), f


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="needs node + playwright")
def test_download_on_a_phone(live, tmp_path):
    srv = live()
    script = """
const {chromium, devices} = require('playwright');
const fs = require('fs');
(async () => {
  const [base, pin, text] = process.argv.slice(1);
  const b = await chromium.launch(), out = {asked: []}, errors = [];
  const p = await (await b.newContext({...devices['Pixel 7']})).newPage();
  p.on('pageerror', e => errors.push(e.message));
  let accept = false, posts = 0;
  p.on('dialog', d => { out.asked.push(d.message()); return accept ? d.accept() : d.dismiss(); });
  await p.goto(base); await p.fill('[name=pin]', pin); await p.click('button');
  await p.click('[data-tab=import]'); await p.fill('#importForm [name=label]', 'Home');
  await p.fill('#importForm textarea', text); await p.click('#importForm button');
  await p.waitForSelector('#ranking [data-run]'); await p.click('[data-tab=compare]');
  await p.click('#m3uForm button');
  await p.waitForFunction(() => document.querySelector('#toast').textContent.includes('No channel has'));
  out.askedWhenEmpty = out.asked.length;
  await p.route('**/api/export/playlist?*', r => r.fulfill({json: {channels: 3, sources: ['Home']}}));
  p.on('request', r => { if (r.method() === 'POST' && r.url().endsWith('/api/export/playlist')) posts++; });
  await p.click('#m3uForm button');
  await p.waitForFunction(() => !document.querySelector('#m3uForm button').disabled);
  out.postsAfterNo = posts; accept = true;
  const [d] = await Promise.all([p.waitForEvent('download'), p.click('#m3uForm button')]);
  out.name = d.suggestedFilename(); out.text = fs.readFileSync(await d.path(), 'utf8');
  out.cut = await p.evaluate(() => [...document.querySelectorAll('main *')].filter(e => e.offsetParent
    && e.getBoundingClientRect().right > innerWidth + 1).map(e => e.outerHTML.slice(0, 80)));
  console.log(JSON.stringify({...out, errors})); await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
    r = subprocess.run([NODE, "-e", script, srv.base, srv.pin(), m3u(("One", "http://127.0.0.1:9/1"))],
                       capture_output=True, text=True, timeout=50)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["askedWhenEmpty"] == 0 and out["postsAfterNo"] == 0 and len(out["asked"]) == 2
    assert "3 channels from: Home" in out["asked"][0] and "passwords" in out["asked"][0]
    assert out["name"] == "best-channels.m3u8" and out["text"] == "#EXTM3U\n"
    assert out["cut"] == [] and out["errors"] == []
