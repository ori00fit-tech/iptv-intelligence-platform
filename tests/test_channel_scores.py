"""One channel's score and confidence, computed from its stored tests."""
import json
import subprocess
import time

import pytest

from app.analysis.channels import DAY, Measured, score_channel
from app.config import ChannelScoringConfig, load_config
from app.crypto import Cipher
from app.database import DB
from app.models import Channel, ProbeResult, TestStatus
from app.selection import Selection
from app.service import (build_and_store_result, channels_for, chosen_for, import_playlist,
                         list_channels, trend)
from tests.conftest import write_config
from tests.test_channels import U, good, m3u
from tests.test_security_web import HAS_PLAYWRIGHT, NODE

CFG = load_config()
NOW = 1_800_000_000.0
CH = Channel(name="A", url="http://a.test/1", id=1)
PERFECT = dict(avg_bitrate_kbps=8000, time_to_first_frame_s=1.0, height=1080)


def failed(c, **kw):
    return ProbeResult(url=c.url, name=c.name, channel_id=c.id, status=TestStatus.TEST_FAILED,
                       repeats_done=3, repeats_ok=0, **kw)


def score(*tests, last=None):
    """Tests are (days ago, probe)."""
    return score_channel([(NOW - d * DAY, Measured.of(p.to_dict())) for d, p in tests], CFG.scoring, NOW, last)


def perfect(**kw):
    return good(CH, **{**PERFECT, **kw})


# ---------- the score ----------
@pytest.mark.parametrize("change,expected", [
    ({}, 100),
    ({"rebuffer_ratio": 0.10}, 60),              # stability is worth 40
    ({"rebuffer_ratio": 0.05}, 80),
    ({"interruptions": 3}, 60),
    ({"time_to_first_frame_s": 8.0}, 75),        # startup 25
    ({"height": 240}, 80),                       # resolution 20
    ({"avg_bitrate_kbps": 500}, 85),             # bitrate 15
    ({"repeats_ok": 2, "repeats_done": 4}, 50),  # half of the attempts played
])
def test_agreed_weights(change, expected):
    p = perfect(**change)
    assert score((1, p), (2, p))["score"] == expected


def test_failures_count_against_a_channel():
    r = score((1, perfect()), (2, failed(CH)), (3, perfect()), (4, perfect()))
    assert r["score"] == 75 and r["play_ratio"] == 0.75
    assert r["startup_s"] == 1.0 and r["height"] == 1080     # typical values of what played
    r = score((1, failed(CH)), (2, failed(CH)))
    assert r["score"] == 0 and r["startup_s"] is None and r["stalled_ratio"] is None


def test_no_score_without_enough_measurement():
    assert (score()["score"], score()["why"]) == (None, "Not tested yet")
    one = score((1, perfect()))
    assert one["score"] is None and one["confidence"] is None and one["why"] == "1 of at least 2 tests"
    for missing in ("height", "rebuffer_ratio", "avg_bitrate_kbps", "time_to_first_frame_s"):
        r = score((1, perfect()), (2, perfect(**{missing: None})))
        assert r["score"] is None and "measured" in r["why"], missing


def test_only_recent_tests_count():
    bad, now_good = perfect(rebuffer_ratio=0.10), perfect()
    assert score((1, now_good), (2, now_good), (31, bad), (40, bad))["score"] == 100
    old = score((31, now_good), (32, now_good), last=NOW - 31 * DAY)
    assert old["score"] is None and old["why"] == "No test in the last 30 days"
    newest = [(d / 10, now_good) for d in range(20)]
    assert score(*newest, *[(5, bad)] * 10)["score"] == 100


# ---------- the confidence ----------
@pytest.mark.parametrize("days,expected", [
    ([0, 1], "low"),
    ([0, 1, 2], "medium"),
    ([0, 1, 2, 3, 4], "medium"),
    ([0, 1, 2, 3, 4, 5], "high"),
    ([6.9, 8, 9, 10, 11, 12], "high"),
    ([7.1, 8, 9, 10, 11, 12], "medium"),                     # nothing this week
    ([i / 24 / 60 for i in range(12)], "low"),               # twelve tests in twelve minutes
    ([i / 24 for i in range(6)], "high"),
])
def test_confidence(days, expected):
    r = score(*[(d, perfect()) for d in days])
    assert r["confidence"] == expected and r["score"] == 100


# ---------- from the database ----------
@pytest.fixture()
def db(tmp_path):
    return DB(tmp_path / "q.db", Cipher(b"\x07" * 32))


def test_scores_come_from_every_kind_of_test_and_follow_the_channel(db, monkeypatch):
    import app.database as database
    text = m3u(*[(n, U + f"{n}.ts") for n in "ABCDE"])
    sid = import_playlist(db, "S", text)["source_id"]
    ids = {c.name: c.id for c in channels_for(db, sid)}

    def run(days_ago, probe, **sel):
        monkeypatch.setattr(database.time, "time", lambda t=time.time() - days_ago * DAY: t)
        chosen = chosen_for(db, sid, Selection(**sel))
        build_and_store_result(db, CFG, sid, [probe(c) for c in chosen.channels], chosen)
        monkeypatch.undo()

    def quality(**kw):
        d = list_channels(db, CFG, sid, Selection(), **kw)
        return {c["name"]: c["quality"] for c in d["channels"]}
    assert quality()["A"]["why"] == "Not tested yet"
    run(40, failed, channel_id=ids["B"])
    run(3, lambda c: good(c, **PERFECT), search="a")
    run(2, lambda c: failed(c) if c.name == "C" else good(c, **PERFECT, **(
        {"rebuffer_ratio": 0.05} if c.name == "D" else {})))
    run(1, lambda c: failed(c) if c.name == "C" else good(c, **PERFECT, **(
        {"rebuffer_ratio": 0.05} if c.name == "D" else {})))
    q = quality()
    assert [q[n]["score"] for n in "ABCDE"] == [100, 100, 0, 80, 100]
    assert (q["A"]["tests"], q["A"]["confidence"], q["B"]["tests"]) == (3, "medium", 2)
    # Another address after an update: still the same channel, and its tests.
    import_playlist(db, "", text.replace("a.test", "b.test") + f"#EXTINF:-1,F\n{U}F.ts\n", update=sid)
    assert quality()["A"] == q["A"]
    assert list(quality(best_first=True)) == ["A", "B", "E", "D", "C", "F"]
    assert list(quality(best_first=True, limit=2, offset=3)) == ["D", "C"]
    # Only old tests: known to have been tested, but no score.
    monkeypatch.setattr("app.service.time.time", lambda t=time.time() + 60 * DAY: t)
    assert quality()["A"]["why"] == "No test in the last 30 days"


def test_a_refused_address_is_not_a_failure(db):
    """Blocked by this app's own rules, which says nothing about the channel."""
    sid = import_playlist(db, "S", m3u(("A", U + "1.ts"), ("B", U + "2.ts")))["source_id"]

    def refused(c):
        return ProbeResult(url=c.url, name=c.name, channel_id=c.id, error="Not tested: blocked")
    a, b = channels_for(db, sid)
    for probe in (good, good, refused, refused):
        build_and_store_result(db, CFG, sid, [probe(a, **PERFECT) if probe is good else probe(a), refused(b)])
    x, y = (c["quality"] for c in list_channels(db, CFG, sid, Selection())["channels"])
    assert (x["score"], x["tests"]) == (100, 2)
    assert y["score"] is None and "refused" in y["why"] and y["play_ratio"] is None
    assert trend(db, CFG, sid, b.id)["tests_total"] == 0


def test_v020_results_never_reach_a_channel_score(db, tmp_path):
    from tests.test_history import OLD
    sid = import_playlist(db, "S", m3u(("A", U + "1.ts")))["source_id"]
    for _ in range(3):
        db.add_run(sid, "STREAM_TESTED", 90.0, {**OLD, "probes": [good(CH, **PERFECT).to_dict()]})
    db.connection.execute("DELETE FROM run_channels")        # as v0.2.0 left it
    db.connection.commit()
    db.close()
    db = DB(tmp_path / "q.db", Cipher(b"\x07" * 32))        # links what can be linked
    d = list_channels(db, CFG, sid, Selection())
    assert d["channels"][0]["quality"]["why"] == "Not tested yet" and not d["channels"][0]["tried"]


# ---------- settings ----------
def test_settings(tmp_path):
    import yaml
    path = write_config(tmp_path)
    raw = yaml.safe_load(path.read_text())
    assert load_config(path).scoring.channel == ChannelScoringConfig()   # file = built-in values
    del raw["scoring"]["channel"]                                        # a v0.2.1 file
    path.write_text(yaml.safe_dump(raw))
    assert load_config(path).scoring.channel == ChannelScoringConfig()
    for wrong in ({"weights": {"stability": 1.0}}, {"min_tests": 0}, {"high_tests": 2},
                  {"fresh_days": 99}, {"weights": {"stability": 1.5, "stream_startup": -0.5,
                                                   "resolution": 0, "bitrate": 0}}):
        raw["scoring"]["channel"] = wrong
        path.write_text(yaml.safe_dump(raw))
        with pytest.raises(ValueError):
            load_config(path)


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="needs node + playwright")
def test_scores_on_a_phone(live, tmp_path):
    srv = live()
    script = """
const {chromium, devices} = require('playwright');
(async () => {
  const [base, pin, text, shot] = process.argv.slice(1);
  const b = await chromium.launch(), out = {}, errors = [];
  const p = await (await b.newContext({...devices['Pixel 7']})).newPage();
  p.on('pageerror', e => errors.push(e.message));
  // Shown values are chosen here; the app's own numbers are tested elsewhere.
  const q = {score: null, confidence: null, tests: 0, last_tested: null, why: 'Not tested yet',
    play_ratio: null, startup_s: null, bitrate_kbps: null, height: null, stalled_ratio: null};
  const asked = [];
  await p.route('**/api/sources/*/channels?*', async r => {
    asked.push(new URL(r.request().url()).searchParams.get('sort'));
    const res = await r.fetch(), d = await res.json(), t = 1.8e9;
    Object.assign(d.channels[0], {tried: true, quality: {...q, score: 91.2, confidence: 'high', tests: 6,
      last_tested: t, play_ratio: 1, startup_s: 1.3, bitrate_kbps: 5200, height: 1080, stalled_ratio: 0}});
    Object.assign(d.channels[1], {tried: true, quality: {...q, tests: 1, last_tested: t,
      why: '1 of at least 2 tests <img src=x onerror=window.bad=1>', play_ratio: 1, startup_s: 2}});
    await r.fulfill({response: res, json: d});
  });
  await p.goto(base); await p.fill('[name=pin]', pin); await p.click('button');
  await p.click('[data-tab=import]'); await p.fill('#importForm [name=label]', 'Home');
  await p.fill('#importForm textarea', text); await p.click('#importForm button');
  await p.click('#ranking [data-chan]'); await p.waitForSelector('.pickrow .conf-high');
  out.rows = await p.locator('.pickrow').allInnerTexts();
  await p.check('#chBest'); await p.waitForTimeout(300);
  out.asked = asked;
  out.cut = await p.evaluate(() => [...document.querySelectorAll('main *')].filter(e => e.offsetParent
    && e.getBoundingClientRect().right > innerWidth + 1).map(e => e.outerHTML.slice(0, 80)));
  await p.locator('#channelsPanel').screenshot({path: shot});
  console.log(JSON.stringify({...out, errors, bad: await p.evaluate(() => window.bad || 0)}));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
    text = m3u(("beIN Sports 1 FHD", U + "1.ts"), ("Two", U + "2.ts"), ("Three", U + "3.ts"))
    r = subprocess.run([NODE, "-e", script, srv.base, srv.pin(), text, str(tmp_path / "q.png")],
                       capture_output=True, text=True, timeout=50)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert "91.2" in out["rows"][0] and "high confidence" in out["rows"][0].lower()
    assert "stalled 0.0%" in out["rows"][0]
    assert "No score" in out["rows"][1] and "1 of at least 2 tests" in out["rows"][1]
    assert "stalled" not in out["rows"][1] and "score" not in out["rows"][2].lower()
    assert out["asked"][0] == "playlist" and out["asked"][-1] == "score"
    assert out["cut"] == [] and out["errors"] == [] and out["bad"] == 0
