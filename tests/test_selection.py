"""Choosing what to test, and what such a result may and may not claim."""
import json
import subprocess
import time

import pytest

import app.analysis.benchmark as bench
from app.config import load_config
from app.crypto import Cipher
from app.database import DB, restorable_content
from app.models import ProbeResult, TestStatus
from app.selection import Selection
from app.service import (build_and_store_result, channels_for, chosen_for, dashboard_data,
                         import_playlist, list_channels)
from tests.test_channels import U, good, m3u
from tests.test_security_web import HAS_PLAYWRIGHT, NODE

CIPHER = Cipher(b"\x07" * 32)
CFG = load_config()
SPORTS = [(f"Match {i}", U + f"s{i}.ts") for i in range(5)]
NEWS = [(f"Report {i}", U + f"n{i}.ts") for i in range(5)]
TEXT = m3u(*SPORTS, group="Sports") + m3u(*NEWS, group="News")


@pytest.fixture()
def db(tmp_path):
    return DB(tmp_path / "s.db", CIPHER)


@pytest.fixture()
def sid(db):
    return import_playlist(db, "S", TEXT)["source_id"]


def run(db, sid, probe=good, take=None, **selection):
    chosen = chosen_for(db, sid, Selection(**selection))
    return build_and_store_result(db, CFG, sid, [probe(c) for c in chosen.channels[:take]], chosen)


def failed(c):
    return ProbeResult(url=c.url, name=c.name, channel_id=c.id, status=TestStatus.TEST_FAILED)


def shown(db):
    d = dashboard_data(db)
    return d["sources"][0], d["summary"]


def names(db, sid, **selection):
    return [c.name for c in chosen_for(db, sid, Selection(**selection)).channels]


def test_each_condition_narrows_the_choice(db, sid):
    ids = {c.name: c.id for c in channels_for(db, sid)}
    assert len(names(db, sid)) == 10
    assert names(db, sid, category="News") == names(db, sid, search="rEPORT") == [n for n, _ in NEWS]
    assert names(db, sid, group="sports") == [n for n, _ in SPORTS]
    assert names(db, sid, group="sports", search="4 match") == ["Match 4"]
    assert names(db, sid, channel_id=ids["Report 2"]) == ["Report 2"]
    db.set_favorite(sid, ids["Match 1"], True)
    db.set_favorite(sid, ids["Report 1"], True)
    assert names(db, sid, favorites=True) == ["Match 1", "Report 1"]
    assert names(db, sid, favorites=True, category="News") == ["Report 1"]
    db.set_favorite(sid, ids["Match 1"], False)
    assert names(db, sid, favorites=True) == ["Report 1"]
    for nothing in ({"search": "zzz"}, {"channel_id": 999}, {"group": "arabic"}):
        with pytest.raises(ValueError):
            chosen_for(db, sid, Selection(**nothing))


def test_untried_covers_the_whole_list_and_then_ends(db, sid):
    seen = []
    for _ in range(4):
        probes = run(db, sid, probe=failed if seen else good, take=3, untried=True)["probes"]
        seen += [p["name"] for p in probes]
    assert sorted(seen) == sorted(n for n, _ in SPORTS + NEWS)      # failures count as tried
    with pytest.raises(ValueError):
        chosen_for(db, sid, Selection(untried=True))


def test_chosen_channels_never_change_the_source_score(db, sid):
    for c in channels_for(db, sid)[:4]:
        db.set_favorite(sid, c.id, True)
    # Variety of content is a quality of a source, not of four channels.
    assert run(db, sid, probe=lambda c: good(c, avg_bitrate_kbps=8000), favorites=True)["score"] == 100
    s, summary = shown(db)
    assert s["status"] == "NOT_TESTED" and s["score"] is None and summary["best_overall"] is None
    assert "Only chosen channels" in s["notes"][0] and s["groups"] == {}
    whole = run(db, sid, probe=lambda c: good(c, avg_bitrate_kbps=2000))
    assert run(db, sid, favorites=True)["score"] > whole["score"]
    run(db, sid, probe=failed, category="News")
    s, summary = shown(db)
    assert s["score"] == whole["score"] and summary["best_overall"] == "S"
    assert [r["about"] for r in db.list_runs(sid)] == ["News", "favorites", None, "favorites"]


def test_partial_mark_survives_a_sealed_result_and_a_backup(db, tmp_path):
    """Some results are stored encrypted as a whole, unreadable to SQL."""
    sid = import_playlist(db, "S", TEXT.replace('"News"', '"sealed"'))["source_id"]
    whole = run(db, sid)
    run(db, sid, probe=lambda c: good(c, height=240), category="sealed")
    sports = run(db, sid, probe=lambda c: good(c, height=480), group="sports")["score"]
    run(db, sid, category="sealed")
    raw = db.connection.execute("SELECT result_json FROM runs ORDER BY id DESC").fetchone()[0]
    assert raw.startswith('{"sealed"')
    db.set_favorite(sid, channels_for(db, sid)[0].id, True)
    other = DB(tmp_path / "o.db", Cipher(b"\x09" * 32))
    other.replace_content(restorable_content(db.snapshot()))
    for d in (db, other):
        assert shown(d)[0]["score"] == whole["score"]
        assert names(d, sid, favorites=True) == ["Match 0"]
        assert shown(d)[0]["groups"]["sports"]["score"] == sports


def test_best_sports_follows_the_newest_real_test_of_sports(db, sid):
    run(db, sid, group="sports")
    first = shown(db)[0]["groups"]["sports"]["score"]
    assert shown(db)[1]["best_sports"] == "S" and first is not None
    # Too few, or picked by hand: neither can replace it.
    run(db, sid, probe=lambda c: good(c, height=240), take=2)
    run(db, sid, probe=lambda c: good(c, height=240), search="match 1")
    run(db, sid, probe=lambda c: good(c, height=240), group="sports", untried=False, search="match",
        take=2)
    assert shown(db)[0]["groups"]["sports"]["score"] == first
    # Enough sports channels were tried and failed: the claim ends.
    run(db, sid, probe=failed, group="sports")
    s, summary = shown(db)
    assert s["groups"]["sports"]["score"] is None and summary["best_sports"] is None


def test_hand_picked_sports_channels_do_not_judge_sports(db, sid):
    for c in channels_for(db, sid)[:4]:                             # 4 of the 5
        db.set_favorite(sid, c.id, True)
    run(db, sid, favorites=True)
    assert shown(db)[1]["best_sports"] is None


def test_a_favorite_belongs_to_its_source(db, sid):
    other = import_playlist(db, "Other", TEXT)["source_id"]
    cid = channels_for(db, other)[0].id
    assert not db.set_favorite(sid, cid, True) and db.favorite_ids(other) == set()
    assert db.set_favorite(other, cid, True) and db.favorite_ids(sid) == set()


def test_favorites_survive_a_playlist_update(db, sid):
    c = channels_for(db, sid)[3]
    db.set_favorite(sid, c.id, True)
    import_playlist(db, "", TEXT.replace("a.test/live/u1/p1", "b.test/live/u2/p2"), update=sid)
    kept, = chosen_for(db, sid, Selection(favorites=True)).channels
    assert (kept.id, kept.name) == (c.id, c.name) and "b.test" in kept.url
    # Gone from the playlist: neither listed nor tested. Back again: still a favorite.
    import_playlist(db, "", TEXT.replace(f"{c.name}\n", "Else\n").replace("s3.ts", "x.ts"), update=sid)
    assert list_channels(db, sid, Selection(favorites=True), None, 0)["total"] == 0
    import_playlist(db, "", TEXT, update=sid)
    assert names(db, sid, favorites=True) == [c.name]


def test_over_http(client, monkeypatch):
    probed = []

    async def fake(ch, cfg, *_):
        probed.append(ch.name)
        return good(ch)
    monkeypatch.setattr(bench, "_probe_channel", fake)
    sid = client.post("/api/sources/import", data={"label": "h", "playlist_text": TEXT}).json()["source_id"]
    base = f"/api/sources/{sid}"
    try:
        page = client.get(f"{base}/channels", params={"category": "News", "limit": 2, "offset": 4})
        d = page.json()
        assert d["total"] == 5 and [c["name"] for c in d["channels"]] == ["Report 4"]
        assert d["choices"]["all"] == 10 and d["choices"]["groups"] == {"sports": 5}
        assert "p1" not in page.text and "u1" not in page.text
        cid = d["channels"][0]["id"]
        for path, on, code in ((f"{base}/channels/{cid}/favorite", True, 200),
                               (f"{base}/channels/999999/favorite", True, 404),
                               (f"/api/sources/nope/channels/{cid}/favorite", True, 404)):
            assert client.put(path, json={"on": on}).status_code == code

        # A mistake in the choice must never test everything instead.
        for wrong, code in (({"favourites": True}, 422), ({"group": "x"}, 422),
                            ({"search": "zzz"}, 400), ({"channel_id": 999999}, 400)):
            for path in ("benchmark", "benchmark/sync"):
                assert client.post(f"{base}/{path}", json={"select": wrong}).status_code == code
        assert client.get(f"{base}/channels", params={"favourites": "1"}).status_code == 422
        assert probed == []

        job = client.post(f"{base}/benchmark", json={"select": {"favorites": True}, "sample_size": 5}).json()
        assert job["about"] == "favorites"
        for _ in range(50):
            if client.get(f"/api/jobs/{job['job_id']}").json()["status"] == "completed":
                break
            time.sleep(0.05)
        assert probed == ["Report 4"]
        r = client.post(f"{base}/benchmark/sync", json={"select": {"group": "sports"}, "sample_size": 2})
        assert len(probed) == 3 and "Sports" in r.json()["notes"][-1]
        assert client.get(f"{base}/channels", params={"untried": True}).json()["total"] == 7
        assert client.get(f"{base}/history").json()["runs"][0]["about"] == "Sports"
    finally:
        client.delete(base)


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="needs node + playwright")
def test_choosing_on_a_phone(live, tmp_path):
    srv = live()                                  # private targets refused: fails fast
    text = m3u(*[(f"Match {i}", f"http://127.0.0.1:9/{i}") for i in range(60)], group="Sports") + \
        m3u(("<img src=x onerror=window.bad=1>", "http://127.0.0.1:9/n"), group="<b>zz</b>")
    script = """
const {chromium, devices} = require('playwright');
(async () => {
  const [base, pin, text, shot] = process.argv.slice(1);
  const b = await chromium.launch(), out = {};
  const p = await (await b.newContext({...devices['Pixel 7']})).newPage();
  const errors = []; p.on('pageerror', e => errors.push(e.message));
  const button = t => p.waitForFunction(x => document.querySelector('#chTest').textContent === x, t);
  const finished = () => p.waitForFunction(() => activeJob === null);
  await p.goto(base); await p.fill('[name=pin]', pin); await p.click('button');
  await p.click('[data-tab=import]'); await p.fill('#importForm [name=label]', 'Home');
  await p.fill('#importForm textarea', text); await p.click('#importForm button');
  await p.click('#ranking [data-chan]'); await button('Test 10 of 61');
  out.first = await p.locator('.pickrow').count();
  await p.click('#chMore'); await p.waitForFunction(() => document.querySelectorAll('.pickrow').length === 61);
  out.moreHidden = await p.locator('#chMore').isHidden();
  await p.selectOption('#chWhat', 'category:<b>zz</b>'); await button('Test 1 of 1');
  await p.selectOption('#chWhat', 'group:sports'); await button('Test 10 of 60');
  await p.fill('#chSearch', 'match 5'); await button('Test 10 of 15');
  await p.click('.pickrow [data-star]');
  await p.waitForSelector('.star.on');
  out.favText = await p.locator('#chWhat option[value=favorites]').textContent();
  out.cut = await p.evaluate(() => [...document.querySelectorAll('main *')].filter(e => e.offsetParent
    && e.getBoundingClientRect().right > innerWidth + 1).map(e => e.outerHTML.slice(0, 80)));
  out.small = await p.evaluate(() => [...document.querySelectorAll('.pickrow button, #ranking td:last-child button')]
    .filter(e => e.getBoundingClientRect().height < 44).length);
  await p.screenshot({path: shot, fullPage: true});
  await p.click('.pickrow [data-one]');
  await p.waitForSelector('#liveLog .fail'); await finished();
  out.oneLabel = await p.locator('#liveLabel').textContent();
  await p.fill('#chSearch', ''); await p.selectOption('#chWhat', 'all'); await p.check('#chUntried');
  await button('Test 10 of 60');
  await p.click('#chTest'); await button('Test 10 of 50'); await finished();
  await p.uncheck('#chUntried'); await p.selectOption('#chWhat', 'favorites'); await button('Test 1 of 1');
  await p.click('#ranking [data-hist]'); await p.waitForSelector('#histTable [data-rid]');
  out.history = await p.locator('#histTable tbody').innerText();
  console.log(JSON.stringify({...out, errors, bad: await p.evaluate(() => window.bad || 0)}));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
    r = subprocess.run([NODE, "-e", script, srv.base, srv.pin(), text, str(tmp_path / "s.png")],
                       capture_output=True, text=True, timeout=50)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["first"] == 50 and out["moreHidden"] and out["favText"] == "★ Favorites (1)"
    assert out["cut"] == [] and out["small"] == 0 and out["errors"] == [] and out["bad"] == 0
    assert out["oneLabel"] == "Benchmark · Home · Match 5"
    assert "Match 5" in out["history"] and "not tested yet" in out["history"]
