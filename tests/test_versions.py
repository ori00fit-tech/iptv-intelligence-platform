"""Recognizing versions of one channel, and naming the best."""
import json
import subprocess

import pytest

from app.config import load_config
from app.crypto import Cipher
from app.database import DB, restorable_content
from app.names import may_be_same, parse
from app.selection import Selection
from app.service import (build_and_store_result, channels_for, chosen_for, import_playlist,
                         list_versions)
from app.versions import order, verdict
from tests.test_channel_scores import PERFECT, failed
from tests.test_channels import good, m3u
from tests.test_security_web import HAS_PLAYWRIGHT, NODE

CFG = load_config()
WEIGHTS = CFG.scoring.channel.weights


def relation(a, b):
    x, y = (parse(*(n if isinstance(n, tuple) else (n, ""))) for n in (a, b))
    if x.identity == y.identity:
        return "same"
    return "ask" if x.loose == y.loose and may_be_same(x.identity, y.identity) else "different"


@pytest.mark.parametrize("a,b,expected", [
    ("beIN Sports 1 HD", "BEIN SPORTS 1 (Backup)", "same"),
    ("beIN Sports 1", "beIN Sports 01 ᶠᴴᴰ H.265", "same"),
    ("AR| beIN Sports 1", "[AR] beIN Sports 1 4K", "same"),
    ("AR| beIN Sports 1", "beIN Sports 1 (AR)", "same"),
    ("AR| beIN Sports 1", ("beIN Sports 1", "Arabic Sports"), "same"),
    ("الجزيرة HD", "الجَزيرة", "same"),
    ("beIN Sports ١", "beIN Sports 1", "same"),
    ("Canal+", "Canal Plus HD", "same"),
    # possible, but not certain
    ("AR| beIN Sports 1", "beIN Sports 1", "ask"),
    ("AR| MBC 1", "EG| MBC 1", "ask"),
    ("beIN Sport 1", "beIN Sports 1", "ask"),
    ("Al Jazeera TV", "AlJazeera", "ask"),
    # different channels
    ("AR| beIN Sports 1", "FR| beIN Sports 1", "different"),
    ("MA| 2M Sat", "EG| 2M Sat", "different"),
    (("beIN Sports 1", "FRANCE"), ("beIN Sports 1", "ARABIC"), "different"),
    ("beIN Sports 1", "beIN Sports 2", "different"),
    ("beIN Sports 1", "beIN Sports 11", "different"),
    ("Canal+", "Canal", "different"),
    ("ITV 1", "ITV 1 +1", "different"),
    ("Al Jazeera", "Al Jazeera English", "different"),
])
def test_names(a, b, expected):
    assert relation(a, b) == relation(b, a) == expected


@pytest.mark.parametrize("name", ["", "HD", "4K Backup", "12", "#### SPORTS ####",
                                  "http://h.test/live/USER/PASS/1.ts"])
def test_names_that_say_nothing(name):
    assert parse(name).identity is None


def test_two_letter_words_are_not_countries():
    assert parse("In: Treatment").identity.place == "" and parse("X", "Best in Sport").identity.place == ""
    assert parse("X", "FR | AR").identity.place == ""              # two places: unknown


# ---------- grouping, from the database ----------
@pytest.fixture()
def db(tmp_path):
    return DB(tmp_path / "v.db", Cipher(b"\x07" * 32))


def add(db, label, *names):
    return import_playlist(db, label, m3u(*[(n, f"http://{label}.test/live/u1/p1/{i}.ts")
                                            for i, n in enumerate(names)], group="X"))["source_id"]


def groups(db, **kw):
    return list_versions(db, CFG, **kw)["groups"]


def names(g):
    return sorted(f"{v['source']}:{v['name']}" for v in g["versions"])


def test_grouping_and_every_answer_can_be_undone(db):
    a = add(db, "a", "beIN 1 HD", "beIN 1 Backup", "Alone")
    add(db, "b", "beIN 1", "AR| beIN 1", "FR| beIN 1")
    main, = [g for g in groups(db) if len(g["versions"]) == 3]
    assert names(main) == ["a:beIN 1 Backup", "a:beIN 1 HD", "b:beIN 1"]
    assert sorted(s["names"][0]["name"] for s in main["similar"]) == ["AR| beIN 1", "FR| beIN 1"]
    assert not any("Alone" in x for g in groups(db) for x in names(g))
    ar = next(s["pair"] for s in main["similar"] if "AR|" in s["names"][0]["name"])
    fr = next(s["pair"] for s in main["similar"] if "FR|" in s["names"][0]["name"])

    db.decide_names(*ar, True)
    joined, = [g for g in groups(db) if len(g["versions"]) == 4]
    # Now known to be the Arabic one, so the French one is no longer a question.
    assert joined["similar"] == [] and joined["answers"] == [{"pair": ar, "same": True}]
    assert groups(db, show="similar") == []
    db.decide_names(*ar, None)
    db.decide_names(*fr, False)
    main, = [g for g in groups(db) if len(g["versions"]) == 3]
    assert [s["pair"] for s in main["similar"]] == [ar]
    assert main["answers"] == [{"pair": fr, "same": False}]

    # Wrongly grouped by its name: taken out, and put back.
    cid = next(c.id for c in channels_for(db, a) if c.name == "beIN 1 Backup")
    db.set_separate(a, cid, True)
    main = next(g for g in groups(db) if len(g["versions"]) == 2)
    assert [t["name"] for t in main["taken_out"]] == ["beIN 1 Backup"]
    db.set_separate(a, cid, False)
    assert any(len(g["versions"]) == 3 for g in groups(db))


def test_filters_and_pages(db):
    a = add(db, "a", "One HD", "One SD", "Two HD", "Two SD", "Three HD", "Three SD", "Sky Sport", "Sky Sports")
    add(db, "b", "Two 4K")
    assert [g["name"] for g in groups(db)][0].startswith("Two")        # in most sources first
    everything = list_versions(db, CFG)
    assert everything["total"] == 5
    paged = [groups(db, limit=2, offset=o) for o in (0, 2, 4)]
    assert [g["name"] for p in paged for g in p] == [g["name"] for g in everything["groups"]]
    assert len(groups(db, search="thr")) == 1 and len(groups(db, show="similar")) == 2
    db.set_favorite(a, channels_for(db, a)[0].id, True)
    fav, = groups(db, show="favorites")
    assert names(fav) == ["a:One HD", "a:One SD"]
    db.archive_source(a)
    assert groups(db) == []


def test_best_version_from_real_tests(db):
    a, b = add(db, "a", "One FHD", "One Backup"), add(db, "b", "One 4K")

    def run(sid, probe, **sel):
        chosen = chosen_for(db, sid, Selection(**sel))
        build_and_store_result(db, CFG, sid, [probe(c) for c in chosen.channels], chosen)
    g, = groups(db)
    assert g["verdict"] is None
    for _ in range(2):
        run(a, lambda c: good(c, **{**PERFECT, "height": 720}), search="fhd")
    assert groups(db)[0]["verdict"] == "The only version with a score so far"
    for _ in range(2):
        run(b, lambda c: good(c, **{**PERFECT, "rebuffer_ratio": 0.08}))
    run(a, failed, search="backup")
    g, = groups(db)
    assert [v["name"] for v in g["versions"]] == ["One FHD", "One 4K", "One Backup"]
    assert g["verdict"] == ("More stable; the next one is better in one point: "
                            "sharper (1080p against 720p)")
    assert g["versions"][2]["quality"]["score"] is None


def q(score, confidence="high", play=1.0, parts=None, **kw):
    base = {"stability": 1, "stream_startup": 1, "resolution": 1, "bitrate": 1}
    return {"quality": {"score": score, "confidence": confidence, "play_ratio": play, "startup_s": 1,
                        "height": 1080, "parts": {**base, **(parts or {})}, **kw}}


def test_verdicts():
    lucky, known = q(92, "low"), q(90, "high")
    assert order([lucky, known])[0] is known
    assert "less certain" in verdict(order([lucky, known]), WEIGHTS)
    clear = q(97, "low")
    assert order([known, clear])[0] is clear                 # a clear lead still wins
    assert verdict([q(90), q(89.5)], WEIGHTS) == "Practically equal to the next one"
    assert verdict([q(0, play=0), q(0, play=0)], WEIGHTS) is None       # none works
    assert "plays more often (100% against 50%)" in verdict([q(90), q(45, play=0.5)], WEIGHTS).lower()
    only = verdict([q(90), q(80, parts={"stream_startup": 0.6}, startup_s=4)], WEIGHTS)
    assert only == "Starts faster (1 s against 4 s)"
    assert verdict([q(90)], WEIGHTS) is None
    # The reason that weighs most comes first.
    two = [q(90), q(70, parts={"stability": 0.6, "resolution": 0.8}, height=720)]
    assert verdict(two, WEIGHTS) == "More stable, sharper (1080p against 720p)"


def test_answers_survive_updates_and_backups(db, tmp_path):
    a = add(db, "a", "beIN Sport 1", "One", "One HD")
    add(db, "b", "beIN Sports 1")
    ask, = [g for g in groups(db, show="similar") if g["name"] == "beIN Sport 1"]
    db.decide_names(*ask["similar"][0]["pair"], True)
    db.set_separate(a, channels_for(db, a)[1].id, True)
    import_playlist(db, "", m3u(("beIN Sport 1", "http://new.test/9"), ("One", "http://new.test/8"),
                                ("One HD", "http://new.test/7"), group="X"), update=a)
    other = DB(tmp_path / "o.db", Cipher(b"\x09" * 32))
    other.replace_content(restorable_content(db.snapshot()))
    # A channel that left the playlist is not a version to watch.
    import_playlist(db, "", m3u(("beIN Sports 1", "http://b.test/live/u1/p1/0.ts"),
                                ("One 4K", "http://b.test/live/u1/p1/1.ts"), group="X"),
                    update=next(x["id"] for x in db.list_sources() if x["label"] == "b"))
    import_playlist(db, "", m3u(("beIN Sports 1", "http://b.test/live/u1/p1/0.ts"), group="X"),
                    update=next(x["id"] for x in db.list_sources() if x["label"] == "b"))
    assert not any("One 4K" in n for g in groups(db) for n in names(g))
    for d in (db, other):
        assert ["a:beIN Sport 1", "b:beIN Sports 1"] in [names(g) for g in groups(d)]
        one, = [g for g in groups(d) if g["name"] == "One HD"]
        assert [t["name"] for t in one["taken_out"]] == ["One"]


def test_over_http(client):
    def put(path, **body):
        return client.put(path, json=body).status_code
    sid = client.post("/api/sources/import", data={"label": "h", "playlist_text": m3u(
        ("Sky Sport", "http://h.test/live/u9/p9/1.ts"), ("Sky Sports", "http://h.test/live/u9/p9/2.ts"),
        ("Sky Sports HD", "http://h.test/live/u9/p9/3.ts"))}).json()["source_id"]
    try:
        r = client.get("/api/versions", params={"search": "sky", "show": "similar"})
        assert r.json()["total"] == 2 and "p9" not in r.text and "http" not in r.text
        pair = r.json()["groups"][0]["similar"][0]["pair"]
        assert put("/api/versions/answer", pair=pair[::-1], same=True) == 200     # any order
        d = client.get("/api/versions", params={"search": "sky"}).json()
        assert d["total"] == 1 and len(d["groups"][0]["versions"]) == 3
        assert put("/api/versions/answer", pair=pair, same=None) == 200
        assert client.get("/api/versions", params={"search": "sky"}).json()["total"] == 2
        for wrong in ([pair[0]], [pair[0]] * 2, ["x", "y"], ["|http://h/live/u/p/1", "|x"], ["|" + "a" * 600, "|x"]):
            assert put("/api/versions/answer", pair=wrong, same=True) in (400, 422)
        v = d["groups"][0]["versions"][0]
        assert put(f"/api/sources/{sid}/channels/{v['id']}/separate", on=True) == 200
        assert put(f"/api/sources/{sid}/channels/999999/separate", on=True) == 404
        assert put(f"/api/sources/nope/channels/{v['id']}/separate", on=True) == 404
    finally:
        client.delete(f"/api/sources/{sid}")


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="needs node + playwright")
def test_versions_on_a_phone(live, tmp_path):
    srv = live(["127.0.0.1:9"])                          # allowed, but nobody answers
    script = """
const {chromium, devices} = require('playwright');
(async () => {
  const [base, pin, a, bb, shot] = process.argv.slice(1);
  const b = await chromium.launch(), out = {}, errors = [];
  const p = await (await b.newContext({...devices['Pixel 7']})).newPage();
  p.on('pageerror', e => errors.push(e.message));
  await p.goto(base); await p.fill('[name=pin]', pin); await p.click('button');
  for (const [label, text] of [['Home', a], ['Second', bb]]) {
    await p.click('[data-tab=import]'); await p.fill('#importForm [name=label]', label);
    await p.fill('#importForm textarea', text); await p.click('#importForm button');
    await p.waitForFunction(l => STATE.sources.some(s => s.label === l), label);
  }
  await p.click('[data-tab=compare]');
  const versions = n => p.waitForFunction(n => document.querySelectorAll('.ver:first-child .pickrow').length === n, n);
  await versions(2);
  const cut = () => p.evaluate(() => [...document.querySelectorAll('main *')].filter(e => e.offsetParent
    && e.getBoundingClientRect().right > innerWidth + 1).map(e => e.outerHTML.slice(0, 80)));
  out.cut = await cut(); await p.locator('#versionsPanel').screenshot({path: shot});
  await p.locator('.ver:first-child .ask button', {hasText: 'Same'}).first().click(); await versions(3);
  await p.locator('.ver:first-child', {hasText: 'You said'}).getByText('Undo').click(); await versions(2);
  await p.locator('[data-apart]').first().click(); await p.click('[data-back]'); await versions(2);
  for (let i = 0; i < 2; i++) {
    await p.click('.ver:first-child [data-testall]');
    await p.waitForFunction(n => [...document.querySelectorAll('.ver:first-child .pickrow')]
      .every(e => new RegExp(n, 'i').test(e.innerText)), i ? 'confidence 2 tests' : '1 of at least 2');
    await p.waitForFunction(() => activeJob === null && QUEUE.length === 0);
  }
  out.runs = await p.evaluate(async () => { let n = 0; for (const s of STATE.sources)
    n += (await (await fetch(`/api/sources/${s.source_id}/history`)).json()).total; return n; });
  out.text = await p.locator('.ver').first().innerText();
  console.log(JSON.stringify({...out, errors, bad: await p.evaluate(() => window.bad || 0)}));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
    x = "http://127.0.0.1:9/"
    r = subprocess.run([NODE, "-e", script, srv.base, srv.pin(),
                        m3u(("beIN Sports 1 FHD", x + "1"), ("Zed <img src=x onerror=window.bad=1>", x + "2"), group="X"),
                        m3u(("beIN Sports 1 Backup", x + "3"), ("AR| beIN Sports 1", x + "4"),
                            ("Zed <img src=x onerror=window.bad=1> HD", x + "5"), group="X"),
                        str(tmp_path / "v.png")], capture_output=True, text=True, timeout=55)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["cut"] == [] and out["errors"] == [] and out["bad"] == 0
    assert out["runs"] == 4                               # two versions, twice, none skipped
    assert "BEST" not in out["text"]                      # nothing played, so nothing is best
