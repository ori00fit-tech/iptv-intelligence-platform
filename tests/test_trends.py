"""Changes over time: what is reported, and above all what is not."""
import json
import random
import subprocess
import time

import pytest

from app.analysis.channels import DAY
from app.analysis.trends import by_hour, chance, change, separate_times
from app.config import load_config
from app.crypto import Cipher
from app.database import DB
from app.service import build_and_store_result, channels_for, import_playlist, trend
from tests.test_channel_scores import PERFECT, failed
from tests.test_channels import U, good, m3u
from tests.test_security_web import HAS_PLAYWRIGHT, NODE

CFG = load_config()
NOW = 1_800_000_000.0


def days(*values, first=0.5, step=1.0):
    return [(NOW - (first + i * step) * DAY, v) for i, v in enumerate(values)]


def direction(recent, before, least=10, share=0.0):
    r = change(days(*recent) + days(*before, first=8), NOW, least, share)
    return r and r["direction"]


def test_direction():
    high, low = [90, 88, 91, 89], [60, 65, 62, 58]
    assert direction(low, high) == -1 and direction(high, low) == 1
    assert direction([90, 60, 88, 62], [89, 61, 91, 58]) == 0          # varies, no change
    assert direction([84, 85, 84, 85], [90, 91, 90, 91]) == 0          # certain, but tiny
    assert direction([90, 90, 90, 0], [90, 90, 90, 90]) == 0           # one failure is no trend
    assert direction([2.0] * 4, [1.6] * 4, 0.5, 0.25) == 0
    assert direction([2.2] * 4, [1.6] * 4, 0.5, 0.25) == 1
    assert direction([8.6] * 4, [8.0] * 4, 0.5, 0.25) == 0             # 0.6 s of 8 s
    r = change(days(*low) + days(*high, first=8), NOW, 10)
    assert (r["recent"], r["before"], r["times_recent"]) == (61.25, 89.5, 4)


def test_too_little_to_compare():
    assert direction([60] * 3, [90] * 8) is None and direction([60] * 6, [90] * 3) is None
    # Many tests at one moment are one observation.
    burst = [(NOW - DAY - i * 60, 60.0) for i in range(20)]
    assert len(separate_times(burst)) == 1
    assert change(burst + days(*[90] * 6, first=8), NOW, 10) is None
    # Older than 90 days: not part of the comparison.
    assert change(days(*[60] * 5) + days(*[90] * 5, first=91), NOW, 10) is None


def test_chance_is_exact_for_few_values():
    assert chance([1, 2, 3], [4, 5, 6]) == chance([4, 5, 6], [1, 2, 3]) == pytest.approx(1 / 20)
    assert chance([5, 5], [5, 5]) == 1
    assert chance([.1, .2, .3], [.3, .2, .1]) == 14 / 20            # equal sums, despite rounding
    many = [random.Random(1).gauss(0, 1) for _ in range(40)]
    assert chance(many[:20], many[20:]) == chance(many[:20], many[20:])


def test_false_alarms_are_rare():
    """Channels in which nothing changed, some of them failing now and then."""
    rng = random.Random(5)

    def value():
        return 0.0 if rng.random() < 0.1 else rng.gauss(80, 9)
    alarms = sum(direction([value() for _ in range(5)], [value() for _ in range(9)]) != 0
                 for _ in range(300))
    assert alarms <= 24                                                # 8%; about 4% expected


# ---------- hours ----------
def at(day, hour):
    """A local time, whatever the time zone of this computer."""
    return time.mktime((2026, 6, day, hour, 0, 0, 0, 0, -1))


def hours(series):
    return {h["part"]: h for h in by_hour(series, at(30, 23), 10)}


def test_weak_hours():
    series = [(at(d, h), 60 if h == 20 else 90) for d in range(20, 26) for h in (3, 9, 14, 20)]
    r = hours(series)
    assert [p for p in r if r[p]["weak"]] == ["evening"]
    assert (r["evening"]["average"], r["night"]["times"]) == (60, 6)
    assert not any(h["weak"] for h in hours([(t, 90 if v == 90 else 85) for t, v in series]).values())
    # Six bad tests in one evening say something about that evening only.
    one = [(at(20, 18 + i), 60) for i in range(6)] + [(at(d, 9), 90) for d in range(20, 29)]
    assert not hours(one)["evening"]["enough"] and not hours(one)["evening"]["weak"]
    # One bad evening of three is no pattern.
    some = [(at(20 + i, 20), v) for i, v in enumerate((90, 90, 50))] + [(at(d, 9), 90) for d in range(20, 26)]
    assert hours(some)["evening"]["enough"] and not hours(some)["evening"]["weak"]
    empty = hours([])["morning"]
    assert empty["average"] is None and not empty["weak"]


# ---------- from the database ----------
@pytest.fixture()
def db(tmp_path):
    return DB(tmp_path / "t.db", Cipher(b"\x07" * 32))


def store(db, monkeypatch, sid, days_ago, probes):
    import app.database as database
    monkeypatch.setattr(database.time, "time", lambda t=time.time() - days_ago * DAY: t)
    build_and_store_result(db, CFG, sid, probes)
    monkeypatch.undo()


def test_channel_trend(db, monkeypatch):
    sid = import_playlist(db, "S", m3u(("A", U + "1.ts"), ("B", U + "2.ts")))["source_id"]
    a, b = channels_for(db, sid)
    for i in range(5):
        store(db, monkeypatch, sid, 10 + i, [good(a, **PERFECT), good(b, **PERFECT)])
        store(db, monkeypatch, sid, 1 + i, [
            good(a, **{**PERFECT, "time_to_first_frame_s": 5.0}), good(b, **PERFECT)])
    store(db, monkeypatch, sid, 0.7, [
        good(a, **{**PERFECT, "time_to_first_frame_s": 5.0}, repeats_done=4, repeats_ok=2)])
    store(db, monkeypatch, sid, 0.5, [failed(a, error="HTTP 403"), good(b, height=None)])
    r = trend(db, CFG, sid, a.id)
    assert r["startup"]["direction"] == 1 and r["startup"]["recent"] == 5.0
    assert r["quality"]["direction"] == -1
    assert r["tests"][1]["score"] == 43.3                              # half the attempts played
    assert r["tests_total"] == 12 and r["tests"][0]["error"] == "HTTP 403" and r["tests"][0]["score"] == 0
    r = trend(db, CFG, sid, b.id)
    assert (r["quality"]["direction"], r["startup"]["direction"]) == (0, 0)
    assert r["tests"][0]["score"] is None                              # unmeasured, not zero
    assert r["quality"]["times_recent"] == 5


def test_source_trend_is_not_fooled_by_testing_other_channels(db, monkeypatch):
    names = [(n, U + f"{n}.ts") for n in "ABCD"]
    sid = import_playlist(db, "S", m3u(*names))["source_id"]
    c = channels_for(db, sid)
    strong = [good(x, **PERFECT) for x in c[:2]]
    weak = [good(x, **{**PERFECT, "rebuffer_ratio": 0.09}) for x in c[2:]]
    for i in range(5):                       # first the strong channels, then the weak ones
        store(db, monkeypatch, sid, 10 + i, strong)
        store(db, monkeypatch, sid, 1 + i, weak)
    r = trend(db, CFG, sid)
    assert r["quality"]["direction"] == 0 and r["tests"] == [] and r["tests_total"] == 20
    # Now the same channels really get worse.
    for i in range(5):
        store(db, monkeypatch, sid, 1.2 + i, [good(x, **{**PERFECT, "rebuffer_ratio": 0.09}) for x in c[:2]])
    assert trend(db, CFG, sid)["quality"]["direction"] == -1


def test_over_http(client):
    sid = client.post("/api/sources/import", data={
        "label": "h", "playlist_text": m3u(("A", U + "1.ts"))}).json()["source_id"]
    cid = client.get(f"/api/sources/{sid}/channels").json()["channels"][0]["id"]
    r = client.get(f"/api/sources/{sid}/channels/{cid}/trend").json()
    assert r["quality"] is None and r["tests"] == [] and len(r["hours"]) == 4
    assert client.get(f"/api/sources/{sid}/trend").status_code == 200
    client.delete(f"/api/sources/{sid}")
    for path in (f"{sid}/trend", f"{sid}/channels/{cid}/trend", "nope/trend"):
        assert client.get(f"/api/sources/{path}").status_code == 404


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="needs node + playwright")
def test_trend_on_a_phone(live, tmp_path):
    srv = live()
    script = """
const {chromium, devices} = require('playwright');
(async () => {
  const [base, pin, text, shot] = process.argv.slice(1);
  const b = await chromium.launch(), out = {}, errors = [];
  const p = await (await b.newContext({...devices['Pixel 7']})).newPage();
  p.on('pageerror', e => errors.push(e.message));
  // Values are chosen here; the numbers themselves are tested elsewhere.
  const h = (part, average, weak) => ({part, times: 6, average, enough: true, weak});
  await p.route('**/trend', r => r.fulfill({json: {
    quality: {direction: -1, recent: 61.5, before: 88, times_recent: 5, times_before: 9},
    startup: {direction: 1, recent: 4.2, before: 1.4, times_recent: 5, times_before: 9},
    hours: [h('night', 90), h('morning', 88), h('afternoon', 86), h('evening', 55.5, true)],
    tests: [{at: 1.8e9, score: 0, played: 0, time_to_first_frame_s: null,
      error: 'HTTP 403 <img src=x onerror=window.bad=1>'}], tests_total: 14}}));
  await p.goto(base); await p.fill('[name=pin]', pin); await p.click('button');
  await p.click('[data-tab=import]'); await p.fill('#importForm [name=label]', 'Home');
  await p.fill('#importForm textarea', text); await p.click('#importForm button');
  await p.click('#ranking [data-run]');
    await p.waitForSelector('#liveLog .fail'); await p.waitForFunction(() => activeJob === null);
  await p.click('#ranking [data-chan]'); await p.click('[data-trend]');
  await p.waitForSelector('.pickrow .trendbox');
  out.text = await p.locator('.pickrow .trendbox').innerText();
  out.cut = await p.evaluate(() => [...document.querySelectorAll('main *')].filter(e => e.offsetParent
    && e.getBoundingClientRect().right > innerWidth + 1).map(e => e.outerHTML.slice(0, 80)));
  await p.locator('#channelsPanel').screenshot({path: shot});
  await p.click('[data-trend]'); out.closed = await p.locator('.pickrow .trendbox').isHidden();
  await p.click('#ranking [data-hist]'); await p.waitForSelector('#srcTrend .trendbox');
  console.log(JSON.stringify({...out, errors, bad: await p.evaluate(() => window.bad || 0)}));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
    r = subprocess.run([NODE, "-e", script, srv.base, srv.pin(), m3u(("beIN Sports 1", "http://127.0.0.1:9/1")),
                        str(tmp_path / "t.png")], capture_output=True, text=True, timeout=50)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    for part in ("▼ Worse than before", "▼ Starts slower than before", "Weaker: Evening 18–24", "HTTP 403"):
        assert part in out["text"], out["text"]
    assert out["closed"] and out["cut"] == [] and out["errors"] == [] and out["bad"] == 0
