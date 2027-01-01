"""Historical results: kept untouched, labelled, and never ranked."""
import hashlib
import json
import sqlite3
import subprocess

import pytest

from app import export
from app.crypto import Cipher
from app.database import DB
from app.service import dashboard_data
from tests.test_security_web import HAS_PLAYWRIGHT, NODE

CIPHER = Cipher(b"\x07" * 32)

# Schema and result exactly as v0.2.0 wrote them.
V020_SCHEMA = """
CREATE TABLE sources (id TEXT PRIMARY KEY, label TEXT NOT NULL, kind TEXT NOT NULL,
    created_at REAL NOT NULL, channels_total INTEGER DEFAULT 0, meta_json TEXT);
CREATE TABLE channels (id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL,
    name TEXT, url TEXT, category TEXT, country TEXT, language TEXT, group_title TEXT,
    FOREIGN KEY(source_id) REFERENCES sources(id) ON DELETE CASCADE);
CREATE TABLE runs (id INTEGER PRIMARY KEY AUTOINCREMENT, source_id TEXT NOT NULL,
    created_at REAL NOT NULL, status TEXT, score REAL, result_json TEXT,
    FOREIGN KEY(source_id) REFERENCES sources(id) ON DELETE CASCADE);
"""
OLD = {"source_id": "old", "label": "Old", "status": "STREAM_TESTED", "channels_total": 5,
       "channels_tested": 1, "channels_ok": 1, "categories": {"Sports": 5},
       "languages": {"Arabic": 5}, "countries": {}, "score": 99.0, "notes": [],
       "metrics": {"avg_startup_s": 0.05, "avg_bitrate_kbps": 0.1, "avg_resolution_p": 1080.0,
                   "avg_playback_errors": 0.0, "reachable_ratio": 1.0},
       "subscores": {"stability": 1.0},
       "probes": [{"url": "http://h.test/live/U/P/1.ts", "status": "STREAM_TESTED"}]}
NEW = {**OLD, "label": "New", "score": 40.0, "method": 2, "subscores": {"stability": 0.2}}


def digest(path):
    c = sqlite3.connect(path)
    # logo and tvg_id were added to channels after v0.2.0; they are additive and
    # NULL on upgrade, so digest the original columns to prove old rows are unchanged.
    sql = {"sources": "SELECT * FROM sources ORDER BY id",
           "channels": "SELECT id,source_id,name,url,category,country,language,"
                       "group_title FROM channels ORDER BY id",
           "runs": "SELECT * FROM runs ORDER BY id"}
    out = {t: hashlib.sha256(repr(c.execute(q).fetchall()).encode()).hexdigest()
           for t, q in sql.items()}
    c.close()
    return out


@pytest.fixture()
def v020(tmp_path):
    path = tmp_path / "v020.db"
    c = sqlite3.connect(path)
    c.executescript(V020_SCHEMA)
    for i, sid in enumerate(("old", "never")):
        c.execute("INSERT INTO sources VALUES(?,?,?,?,?,?)", (sid, sid.title(), "m3u", i, 5, "{}"))
        c.execute("INSERT INTO channels(source_id,name,url) VALUES(?,?,?)", (sid, "c", "http://h/1"))
    for i in range(25):
        c.execute("INSERT INTO runs(source_id,created_at,status,score,result_json) VALUES(?,?,?,?,?)",
                  ("old", 100 + i, "STREAM_TESTED", 99.0, json.dumps(OLD)))
    c.execute("INSERT INTO runs(source_id,created_at,status,score,result_json) VALUES(?,?,?,?,?)",
              ("old", 1, "STREAM_TESTED", 50.0, "{broken"))
    c.commit()
    c.close()
    return path


def by_id(db):
    d = dashboard_data(db)
    return d["summary"], {s["source_id"]: s for s in d["sources"]}


def test_upgrade_and_use_leave_old_rows_identical(v020):
    before = digest(v020)
    db = DB(v020, CIPHER)
    dashboard_data(db)
    export.to_csv(dashboard_data(db)["sources"])
    db.archive_source("old")
    db.restore_source("old")
    db.close()
    db = DB(v020, CIPHER)                    # a second start
    # Credentials are encrypted in the file; the original values are unchanged.
    original = v020.with_suffix(".original")
    original.write_bytes(db.snapshot())
    assert digest(original) == before


def test_old_results_are_labelled_and_not_ranked(v020):
    db = DB(v020, CIPHER)
    summary, src = by_id(db)
    old = src["old"]
    assert (old["status"], old["score"], old["metrics"]) == ("LEGACY_UNTRUSTED", None, {})
    assert old["legacy"]["score"] == 99.0                    # still visible, as stored
    assert old["legacy"]["metrics"]["avg_bitrate_kbps"] == 0.1
    assert src["never"]["status"] == "NOT_TESTED" and src["never"]["legacy"] is None
    assert summary["sources_scored"] == 0 and summary["sources_legacy"] == 1
    assert [k for k, v in summary.items() if k.startswith(("best", "most", "fast", "high")) and v] == []


def test_a_new_result_wins_whatever_the_old_score_or_date(v020):
    db = DB(v020, CIPHER)
    db.add_source("new", "New", "m3u", 5, {})
    db.add_run("new", "STREAM_TESTED", 40.0, NEW)
    db.add_run("old", "STREAM_TESTED", 30.0, {**NEW, "label": "Old", "score": 30.0})
    # A legacy row dated later (wrong clock, or v0.2.0 used again) must not win.
    db.connection.execute("INSERT INTO runs(source_id,created_at,status,score,result_json)"
                          " VALUES('old',9e9,'STREAM_TESTED',99.0,?)", (json.dumps(OLD),))
    summary, src = by_id(db)
    assert summary["best_overall"] == "New"
    assert (src["old"]["score"], src["old"].get("legacy")) == (30.0, None)


def test_history_is_complete_and_labelled(v020):
    db = DB(v020, CIPHER)
    db.add_run("old", "STREAM_TESTED", 40.0, NEW)
    runs = db.list_runs("old")
    assert len(runs) == db.count_runs("old") == 27
    assert [r["trust"] for r in runs] == ["TRUSTED"] + ["LEGACY_UNTRUSTED"] * 26
    assert runs[-1]["score"] == 50.0                         # unreadable result kept too
    assert [r["id"] for r in db.list_runs("old", 2, 1)] == [r["id"] for r in runs[1:3]]


def test_stored_results_cannot_be_modified(v020):
    db = DB(v020, CIPHER)
    db.add_run("old", "STREAM_TESTED", 40.0, NEW)
    for sql in ("UPDATE runs SET score=1", "UPDATE runs SET result_json='{}' WHERE id=1"):
        with pytest.raises(sqlite3.IntegrityError, match="cannot be modified"):
            db.connection.execute(sql)


def test_exports_mark_old_results(v020):
    rows = dashboard_data(DB(v020, CIPHER))["sources"]
    head, *lines = [ln.split(",") for ln in export.to_csv(rows).splitlines()]
    got = {r[1]: dict(zip(head, r)) for r in lines}
    assert got["Old"]["trust"] == "LEGACY_UNTRUSTED" and got["Old"]["legacy_score"] == "99.0"
    assert got["Old"]["score"] == "" and got["Old"]["avg_bitrate_kbps"] == "UNKNOWN"
    assert got["Never"]["trust"] == "NONE"
    assert json.loads(export.to_json(rows))["sources"]
    assert export.to_pdf(rows).startswith(b"%PDF")


def test_removing_a_source_keeps_its_history(client):
    from app.main import db
    sid = client.post("/api/sources/import", data={
        "label": "keep", "playlist_text": "http://h.test/1"}).json()["source_id"]
    db.add_run(sid, "STREAM_TESTED", 99.0, OLD)
    # Permanent deletion is refused until the source has been archived.
    assert client.delete(f"/api/archive/{sid}").status_code == 404
    assert client.delete(f"/api/sources/{sid}").json() == {"archived": sid}
    assert sid not in client.get("/api/dashboard").text
    assert client.post(f"/api/sources/{sid}/benchmark", json={}).status_code == 404
    assert db.count_runs(sid) == 1 and len(db.get_channels(sid)) == 1
    assert [s["runs"] for s in client.get("/api/archive").json()["sources"]
            if s["source_id"] == sid] == [1]
    assert client.post(f"/api/archive/{sid}/restore").status_code == 200
    assert client.get(f"/api/sources/{sid}/history").json()["runs"][0]["trust"] == "LEGACY_UNTRUSTED"
    client.delete(f"/api/sources/{sid}")
    assert client.delete(f"/api/archive/{sid}").json() == {"deleted": sid}
    assert db.count_runs(sid) == 0 and db.get_source(sid, include_archived=True) is None


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="needs node + playwright")
def test_labels_and_archive_in_a_real_browser(v020, live, tmp_path):
    v020.rename(tmp_path / "test.db")
    srv = live()
    script = """
const {chromium, devices} = require('playwright');
(async () => {
  const [base, pin] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await (await b.newContext({...devices['Pixel 7']})).newPage();
  const errors = [], asked = []; let accept = false;
  p.on('pageerror', e => errors.push(e.message));
  p.on('dialog', d => { asked.push(d.message()); return accept ? d.accept() : d.dismiss(); });
  await p.goto(base); await p.fill('[name=pin]', pin); await p.click('button');
  const row = p.locator('#ranking tbody tr', {hasText: 'Old'});
  await row.waitFor();
  const text = await row.innerText();
  await row.locator('[data-hist]').click();
  await p.waitForSelector('#histTable .LEGACY_UNTRUSTED');
  const marked = await p.locator('#histTable .LEGACY_UNTRUSTED').count();
  // Label and score must fit on the phone's screen without scrolling sideways.
  const cut = await p.evaluate(() => [...document.querySelectorAll('#histTable td, #histTable .pill')]
    .filter(e => e.getBoundingClientRect().right > innerWidth).length);
  await row.locator('[data-del]').click();
  const afterDismiss = await row.count();
  accept = true;
  await row.locator('[data-del]').click();
  await p.locator('#archiveTable tr', {hasText: 'Old'}).waitFor();
  await p.click('[data-restore]');
  await row.waitFor();
  console.log(JSON.stringify({text, marked, cut, afterDismiss, asked: asked.length, errors}));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
    out = subprocess.run([NODE, "-e", script, srv.base, srv.pin()],
                         capture_output=True, text=True, timeout=50)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    assert "LEGACY_UNTRUSTED" in res["text"] and "99" in res["text"]
    assert res["marked"] == 26 and res["cut"] == 0 and res["afterDismiss"] == 1 and res["asked"] == 2
    assert res["errors"] == []
