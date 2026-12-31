"""Channel identity: links from results to channels, and playlist updates."""
import json
import sqlite3
import subprocess

import pytest

from app import backup
from app.analysis.benchmark import benchmark_channels
from app.config import load_config
from app.crypto import Cipher
from app.database import DB, restorable_content
from app.matching import match
from app.models import ProbeResult, TestStatus
from app.service import (NeedsConfirmation, build_and_store_result, channels_for,
                         dashboard_data, import_playlist)
from tests.test_history import NEW
from tests.test_security_web import HAS_PLAYWRIGHT, NODE

CIPHER = Cipher(b"\x07" * 32)


def m3u(*channels, group="News"):
    return "#EXTM3U\n" + "".join(
        f'#EXTINF:-1 group-title="{group}",{name}\n{url}\n' for name, url in channels)


def ch(cid, name, url, removed=0):
    return {"id": cid, "name": name, "url": url, "removed": removed}


def ids(db, sid, **kw):
    return {c["name"]: c["id"] for c in db.get_channels(sid, **kw)}


def good(channel, **kw):
    return ProbeResult(**{**dict(
        url=channel.url, name=channel.name, channel_id=channel.id, status=TestStatus.STREAM_TESTED,
        time_to_first_frame_s=1.0, avg_bitrate_kbps=5000, height=1080, rebuffer_ratio=0.0,
        interruptions=0, playback_errors=0, repeats_done=3, repeats_ok=3), **kw})


def links(db):
    return [tuple(r) for r in db.connection.execute(
        "SELECT run_id,position,channel_id FROM run_channels ORDER BY 1,2")]


@pytest.fixture()
def db(tmp_path):
    return DB(tmp_path / "c.db", CIPHER)


# ---------- recognizing channels ----------
U = "http://a.test/live/u1/p1/"


@pytest.mark.parametrize("old,new,expected", [
    # new account and server: the numbers stay
    ([ch(1, "BBC", U + "7.ts"), ch(2, "CNN", U + "8.ts")],
     [ch(0, "CNN", "http://b.test/live/u2/p2/8.ts"), ch(0, "BBC", "http://b.test/live/u2/p2/7.m3u8")],
     [2, 1]),
    # same name twice: told apart by number
    ([ch(1, "BBC", U + "7.ts"), ch(2, "BBC", U + "8.ts")],
     [ch(0, "BBC", "http://b.test/x/8.ts"), ch(0, "BBC", "http://b.test/x/7.ts")], [2, 1]),
    # same name twice and new numbers: ambiguous, so both are new
    ([ch(1, "BBC", U + "7.ts"), ch(2, "BBC", U + "8.ts")],
     [ch(0, "BBC", U + "17.ts"), ch(0, "BBC", U + "18.ts")], [None, None]),
    # renamed at the same address
    ([ch(1, "BBC", U + "7.ts")], [ch(0, "UK: BBC HD", U + "7.ts")], [1]),
    # the provider swapped numbers: the name decides
    ([ch(1, "BBC", U + "7.ts"), ch(2, "CNN", U + "8.ts")],
     [ch(0, "BBC", U + "8.ts"), ch(0, "CNN", U + "7.ts")], [1, 2]),
    # a removed channel comes back, but never takes the place of a current one
    ([ch(1, "BBC", U + "7.ts", 1)], [ch(0, "BBC", U + "9.ts")], [1]),
    ([ch(1, "BBC", U + "7.ts", 1), ch(2, "BBC", U + "8.ts")], [ch(0, "BBC", U + "9.ts")], [2]),
    # nothing usable, or a broken address
    ([ch(1, None, None)], [ch(0, None, None)], [None]),
    ([ch(1, "", "http://[x/7.ts")], [ch(0, "", "http://[y/7.ts")], [None]),
])
def test_matching(old, new, expected):
    assert match(old, new) == expected


# ---------- links ----------
def test_each_measurement_knows_its_channel(db, monkeypatch):
    import asyncio
    import app.analysis.benchmark as bench

    async def fake(url, cfg, policy):
        return ProbeResult(url=url, status=TestStatus.TEST_FAILED)
    monkeypatch.setattr(bench, "probe_stream", fake)
    cfg = load_config()
    sid = import_playlist(db, "s", m3u(("Same", U + "1.ts"), ("Same", U + "2.ts")))["source_id"]
    channels = channels_for(db, sid)
    probes = asyncio.run(benchmark_channels(channels, cfg.benchmark))
    build_and_store_result(db, cfg, sid, probes)
    assert [x[2] for x in links(db)] == [c.id for c in channels]


def v021(tmp_path, names, probed):
    """A database as v0.2.1 left it: results hold names, not channel ids."""
    path = tmp_path / "old.db"
    db = DB(path, CIPHER)
    db.add_source("s", "S", "m3u", len(names), {})
    db.add_channels("s", [{"name": n, "url": U + f"{i}.ts"} for i, n in enumerate(names)])
    db.add_run("s", "STREAM_TESTED", 50.0, {**NEW, "probes": [{"name": n} for n in probed]})
    for t in ("run_channels", "removed_channels"):
        db.connection.execute(f"DROP TABLE {t}")
    db.connection.commit()
    before = [tuple(r) for r in db.connection.execute("SELECT * FROM runs")]
    db.close()
    return path, before


def test_v021_results_are_linked_only_when_certain(tmp_path):
    secret = "http://h.test/live/USER77/PASS77/1.ts"          # stored redacted in results
    path, before = v021(tmp_path, ["A", "Twice", "Twice", "Probed twice", secret],
                        ["A", "Twice", "Probed twice", "Probed twice", "Unknown", None, secret])
    db = DB(path, CIPHER)
    c = [x["id"] for x in db.get_channels("s")]
    assert [x[2] for x in links(db)] == [c[0], None, None, None, None, None, c[4]]
    assert [tuple(r) for r in db.connection.execute("SELECT * FROM runs")] == before
    copy, = (tmp_path / "backups").glob("before-0.3-*")
    # An unlinked result is not reconsidered after names have changed.
    import_playlist(db, "", m3u(("A", U + "0.ts"), ("Twice", U + "1.ts"), ("Unknown", U + "3.ts"),
                                (secret, U + "4.ts")), update="s", confirmed=True)
    kept = links(db)
    db.close()
    db = DB(path, CIPHER)
    assert links(db) == kept and len(list((tmp_path / "backups").glob("before-0.3-*"))) == 1
    # Restoring the copy, which has no links, creates them again.
    db.replace_content(restorable_content(
        backup.decrypt_backup(copy.read_bytes(), device_key=CIPHER)))
    assert [x[2] for x in links(db)] == [c[0], None, None, None, None, None, c[4]]


# ---------- updating a playlist ----------
def test_update_keeps_history_and_deletes_nothing(db, tmp_path):
    cfg = load_config()
    sid = import_playlist(db, "Mine", m3u(("A", U + "1.ts"), ("B", U + "2.ts"),
                                          ("C", U + "3.ts")))["source_id"]
    build_and_store_result(db, cfg, sid, [good(c) for c in channels_for(db, sid)])
    first, runs = ids(db, sid), [tuple(r) for r in db.connection.execute("SELECT * FROM runs")]
    before = restorable_content(db.snapshot())

    new = "http://b.test/live/u2/p2/"
    r = import_playlist(db, "", m3u(("D", new + "4.ts"), ("B", new + "2.ts"), ("A", new + "1.ts"),
                                    ("E", new + "5.ts"), group="Sports"), update=sid)
    assert r["updated"] == {"added": 2, "changed": 2, "removed": 1, "kept": 2}
    now = ids(db, sid)
    assert (now["A"], now["B"]) == (first["A"], first["B"]) and set(now) == {"A", "B", "D", "E"}
    a = next(c for c in db.get_channels(sid) if c["name"] == "A")
    assert a["url"] == new + "1.ts" and a["category"] == "Sports"
    assert ids(db, sid, include_removed=True)["C"] == first["C"]
    assert [tuple(x) for x in db.connection.execute("SELECT * FROM runs")] == runs
    assert [x[2] for x in links(db)] == [first["A"], first["B"], first["C"]]
    shown, = dashboard_data(db)["sources"]
    assert shown["channels_total"] == 4 and shown["label"] == "Mine" and shown["score"]
    # The addresses are still encrypted, and the state before can be restored.
    assert not any(b"p2/1.ts" in f.read_bytes() for f in tmp_path.rglob("*") if f.is_file())
    copy, = (tmp_path / "backups").glob("before-update-*")
    kept = restorable_content(backup.decrypt_backup(copy.read_bytes(), device_key=CIPHER))
    assert kept == before
    # C returns with its old identity, and a backup carries all of this along.
    import_playlist(db, "", m3u(("A", new + "1.ts"), ("B", new + "2.ts"), ("C", new + "3.ts")),
                    update=sid)
    assert ids(db, sid) == first
    state = restorable_content(db.snapshot())
    assert len(state["removed_channels"]) == 2 and len(state["run_channels"]) == 3
    other = DB(tmp_path / "other.db", Cipher(b"\x09" * 32))
    other.replace_content(state)
    assert restorable_content(other.snapshot()) == state


def test_suspicious_or_failed_updates_change_nothing(db, monkeypatch):
    sid = import_playlist(db, "s", m3u(("A", U + "1.ts"), ("B", U + "2.ts"),
                                       ("C", U + "3.ts")))["source_id"]
    before = restorable_content(db.snapshot())
    wrong = m3u(("X", U + "91.ts"), ("A", U + "1.ts"))
    with pytest.raises(NeedsConfirmation, match="1 of the 3"):
        import_playlist(db, "", wrong, update=sid)
    for empty in ("#EXTM3U\n", "\n"):
        with pytest.raises(ValueError):
            import_playlist(db, "", empty, update=sid, confirmed=True)
    db.connection.execute("CREATE TEMP TRIGGER stop BEFORE UPDATE ON sources"
                          " BEGIN SELECT RAISE(ABORT, 'disk full'); END")
    with pytest.raises(sqlite3.IntegrityError):
        import_playlist(db, "", wrong, update=sid, confirmed=True)
    assert restorable_content(db.snapshot()) == before


def test_update_over_http(client):
    from app.main import db, jobs
    sid = client.post("/api/sources/import", data={
        "label": "h", "playlist_text": m3u(("A", U + "1.ts"), ("B", U + "2.ts"))}).json()["source_id"]

    def update(text, **kw):
        return client.post("/api/sources/import", data={"source_id": sid, "playlist_text": text, **kw})
    other = m3u(("X", U + "8.ts"), ("Y", U + "9.ts"))
    r = update(other)
    assert r.status_code == 409 and r.json()["needs_confirmation"]
    jobs.busy = lambda: True
    try:
        assert update(other, confirm="true").status_code == 409
        assert client.post("/api/sources/import_url", data={
            "source_id": sid, "url": "http://127.0.0.1/x"}).status_code == 409
    finally:
        del jobs.busy
    assert set(ids(db, sid)) == {"A", "B"}
    r = update(other, confirm="true")
    assert r.json()["updated"]["added"] == 2 and "p1" not in r.text
    assert set(ids(db, sid)) == {"X", "Y"}
    assert client.post("/api/sources/import", data={
        "source_id": "nope", "playlist_text": other}).status_code == 404
    client.delete(f"/api/sources/{sid}")


# ---------- best of a kind ----------
def test_best_sports_needs_tested_sports_channels(db):
    cfg = load_config()
    sports = [(f"Match {i}", U + f"{i}.ts") for i in range(3)]
    news = [(f"Report {i}", U + f"n{i}.ts") for i in range(6)]

    def source(label):
        text = m3u(*sports, group="Sports") + m3u(*news, group="News")
        sid = import_playlist(db, label, text)["source_id"]
        return sid, channels_for(db, sid)
    # Excellent, but only its news channels were tested.
    sid, c = source("Untested sports")
    build_and_store_result(db, cfg, sid, [good(x) for x in c if x.category != "Sports"])
    d = dashboard_data(db)
    assert d["summary"]["best_overall"] == "Untested sports"
    assert d["summary"]["best_sports"] is None
    # Weaker overall, with measured sports channels.
    sid, c = source("Tested sports")
    build_and_store_result(db, cfg, sid, [
        good(x, avg_bitrate_kbps=8000) if x.category == "Sports" else good(x, height=360, avg_bitrate_kbps=700) for x in c])
    d = dashboard_data(db)
    assert d["summary"]["best_overall"] == "Untested sports"
    assert d["summary"]["best_sports"] == "Tested sports"
    g = d["sources"][1]["groups"]["sports"]
    assert (g["tested"], g["ok"], g["total"]) == (3, 3, 3)
    assert g["score"] == 100          # variety of content plays no part here


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="needs node + playwright")
def test_update_in_a_real_browser(live):
    srv = live()
    script = """
const {chromium, devices} = require('playwright');
(async () => {
  const [base, pin, a, b, c] = process.argv.slice(1);
  const br = await chromium.launch();
  const p = await (await br.newContext({...devices['Pixel 7']})).newPage();
  const errors = [], asked = []; let accept = false;
  p.on('pageerror', e => errors.push(e.message));
  p.on('dialog', d => { asked.push(d.message()); return accept ? d.accept() : d.dismiss(); });
  await p.goto(base); await p.fill('[name=pin]', pin); await p.click('button');
  const send = async (label, choice, text) => {
    await p.click('[data-tab=import]');
    if (choice) await p.selectOption('#importForm select', {label: choice});
    else await p.fill('#importForm [name=label]', label);
    const hidden = await p.locator('#importForm [data-new]').isHidden();
    await p.fill('#importForm textarea', text); await p.click('#importForm button');
    return hidden;
  };
  const toast = t => p.waitForFunction(x => document.querySelector('#toast').textContent.includes(x), t);
  const labelShown = !(await send('Home', null, a)); await toast('Imported 2');
  await p.waitForSelector('#ranking [data-run]');
  const labelHidden = await send('', 'Update: Home', b); await toast('Updated: 2 kept, 1 new, 0 gone');
  await send('', 'Update: Home', c); await p.waitForFunction(() => !document.querySelector('#importForm button').disabled);
  const total = () => p.evaluate(async () => (await (await fetch('/api/dashboard')).json()).sources.map(s => s.channels_total));
  const afterNo = await total(); accept = true;
  await p.click('#importForm button'); await toast('0 kept, 1 new, 3 gone');
  console.log(JSON.stringify({labelShown, labelHidden, afterNo, afterYes: await total(), asked, errors}));
  await br.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
    a = m3u(("A", U + "1.ts"), ("B", U + "2.ts"))
    out = subprocess.run([NODE, "-e", script, srv.base, srv.pin(), a, a + f"#EXTINF:-1,C\n{U}3.ts\n",
                          m3u(("Z", U + "99.ts"))], capture_output=True, text=True, timeout=50)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    assert res["labelShown"] and res["labelHidden"] and res["errors"] == []
    assert (res["afterNo"], res["afterYes"]) == ([3], [1]) and len(res["asked"]) == 2
