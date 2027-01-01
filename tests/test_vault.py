"""Encryption at rest, the upgrade from v0.2.0, and backups with restore."""
import json
import os
import sqlite3
import stat
import subprocess
import sys
from pathlib import Path

import pytest

from app import backup, database
from app.backup import BackupError, decrypt_backup, encrypt_backup
from app.config import load_config
from app.crypto import Cipher, VaultError, create_key, load_key
from app.database import DB, restorable_content
from app.service import dashboard_data
from tests.test_history import NEW, OLD, V020_SCHEMA
from tests.test_security_web import HAS_PLAYWRIGHT, NODE

ROOT = Path(__file__).resolve().parent.parent
CIPHER = Cipher(b"\x07" * 32)
URL = "http://portal.test:8080/live/SECRETUSER/SECRETPASS/7.ts?token=SECRETTOKEN"
MAC = "00:1A:79:AA:AA:09"
SECRETS = (b"SECRETUSER", b"SECRETPASS", b"SECRETTOKEN", b"AA:AA:09")
PASS = "correct horse battery"


def leaks(folder):
    """Every secret found in the raw bytes of any file, WAL and journals included."""
    return [(p.name, s) for p in Path(folder).rglob("*") if p.is_file()
            for s in SECRETS if s in p.read_bytes()]


def content(path):
    c = sqlite3.connect(path)
    out = {t: c.execute(f"SELECT * FROM {t} ORDER BY id").fetchall()
           for t in ("sources", "channels", "runs")}
    c.close()
    return out


def channels_unchanged(after_rows, before_rows):
    """logo and tvg_id were added to channels after v0.2.0; on upgrade of older
    data they are NULL, so strip the two new trailing columns before comparing
    that every original value is unchanged."""
    got = [tuple(r.values()) for r in after_rows]
    assert all(g[-2:] == (None, None) for g in got)       # new columns stay empty
    return [g[:-2] for g in got] == before_rows


def plain(db):
    return restorable_content(db.snapshot())


@pytest.fixture()
def old(tmp_path):
    """A v0.2.0 database with credentials in every place they could be."""
    folder = tmp_path / "data"
    folder.mkdir()
    c = sqlite3.connect(folder / "v.db")
    c.executescript("PRAGMA journal_mode=WAL;" + V020_SCHEMA)
    c.execute("INSERT INTO sources VALUES('s','قناة','m3u',1,3,?)", (json.dumps({"mac": MAC}),))
    c.execute("INSERT INTO sources VALUES('t',?,'m3u',2,0,NULL)", (URL,))
    for i in range(300):
        c.execute("INSERT INTO channels(source_id,name,url,category) VALUES('s',?,?,'Sports')",
                  (f"ch{i}" if i else f"MAC {MAC}", URL))
    c.execute("INSERT INTO channels(source_id,name,url) VALUES('s',NULL,NULL)")
    bad = {**OLD, "probes": [{"url": URL}]}
    for text in (json.dumps(bad), json.dumps(OLD), "{broken " + URL, None):
        c.execute("INSERT INTO runs(source_id,created_at,status,score,result_json)"
                  " VALUES('s',5,'STREAM_TESTED',99.0,?)", (text,))
    c.commit()
    c.close()
    assert leaks(folder)                          # the check itself works
    return folder / "v.db"


def test_upgrade_encrypts_everything_and_changes_no_value(old):
    before = content(old)
    db = DB(old, CIPHER)
    assert leaks(old.parent) == []                # also while the app is running
    after = plain(db)
    for t, rows in before.items():
        if t == "channels":
            assert channels_unchanged(after[t], rows), t
        else:
            assert [tuple(r.values()) for r in after[t]] == rows, t
    assert db.get_channels("s")[5]["url"] == URL
    src = {s["source_id"]: s for s in dashboard_data(db)["sources"]}["s"]
    assert (src["status"], src["legacy"]["score"]) == ("LEGACY_UNTRUSTED", 99.0)
    with pytest.raises(sqlite3.IntegrityError):   # results are locked again
        db.connection.execute("UPDATE runs SET score=1")
    db.close()
    assert leaks(old.parent) == []
    # The safety copy alone brings the original values back.
    copy, = (old.parent / "backups").iterdir()
    kept = restorable_content(decrypt_backup(copy.read_bytes(), device_key=CIPHER))
    for t, rows in before.items():
        if t == "channels":
            assert channels_unchanged(kept[t], rows), t
        else:
            assert [tuple(r.values()) for r in kept[t]] == rows, t
    # A second start converts nothing and makes no further copy.
    raw = content(old)
    DB(old, CIPHER).close()
    assert content(old) == raw and len(list((old.parent / "backups").iterdir())) == 1


@pytest.mark.parametrize("fault", ["copy unreadable", "copy incomplete", "disk full", "bad encryption", "crash"])
def test_failed_upgrade_changes_nothing(old, monkeypatch, fault):
    before = content(old)
    real = database._convert
    if fault == "copy unreadable":
        monkeypatch.setattr(backup, "write_private", lambda p, d: (
            p.parent.mkdir(exist_ok=True), p.write_bytes(d[:-1] + b"\0")))
    elif fault == "copy incomplete":              # opens fine, but one result is missing
        def partial(self, snapshot=DB.snapshot):
            c = sqlite3.connect(":memory:")
            c.deserialize(snapshot(self))
            c.execute("DELETE FROM runs WHERE id=2")
            c.commit()
            return c.serialize()
        monkeypatch.setattr(DB, "snapshot", partial)
    elif fault == "disk full":
        def full(*a):
            raise OSError(28, "No space left on device")
        monkeypatch.setattr(backup, "write_private", full)
    elif fault == "bad encryption":
        def broken(cipher, table, row, *, seal):
            out = real(cipher, table, row, seal=seal)
            if seal and row.get("id") == 9:
                out["url"] = cipher.seal("http://wrong/", "channels.url|s")
            return out
        monkeypatch.setattr(database, "_convert", broken)
    else:
        def crash(cipher, table, row, *, seal):
            if not seal:                          # first read-back: all rows were just replaced
                raise KeyboardInterrupt
            return real(cipher, table, row, seal=seal)
        monkeypatch.setattr(database, "_convert", crash)
    with pytest.raises((BackupError, OSError, VaultError, KeyboardInterrupt)):
        DB(old, CIPHER)
    assert content(old) == before
    monkeypatch.undo()
    DB(old, CIPHER).close()                       # and it can simply be tried again
    assert leaks(old.parent) == []


def test_interrupted_cleanup_is_finished_at_the_next_start(old, monkeypatch):
    monkeypatch.setattr(DB, "_scrub", lambda self: None)     # stopped right after the commit
    db = DB(old, CIPHER)
    assert leaks(old.parent)
    db.close()
    monkeypatch.undo()
    DB(old, CIPHER)
    assert leaks(old.parent) == []


def test_plaintext_written_later_by_v020_is_encrypted_too(old):
    DB(old, CIPHER).close()
    c = sqlite3.connect(old)
    c.execute("INSERT INTO channels(source_id,name,url) VALUES('t','late',?)", (URL,))
    c.execute("INSERT INTO runs(source_id,created_at,result_json) VALUES('t',6,?)", (URL,))
    c.commit()
    c.close()
    db = DB(old, CIPHER)
    assert leaks(old.parent) == [] and db.get_channels("t")[0]["url"] == URL


def test_text_that_imitates_encrypted_data_is_harmless(tmp_path):
    c = sqlite3.connect(tmp_path / "v.db")
    c.executescript(V020_SCHEMA)
    c.execute("INSERT INTO sources VALUES('s','enc:v1:AAAA','m3u',1,1,'{}')")
    c.execute("INSERT INTO channels(source_id,name,url) VALUES('s','enc:v1:!!',?)", (URL,))
    c.execute("INSERT INTO runs(source_id,created_at,result_json) VALUES('s',1,'{\"sealed\": 5}')")
    c.commit()
    c.close()
    before = content(tmp_path / "v.db")
    db = DB(tmp_path / "v.db", CIPHER)
    db.add_source("n", "enc:v1:BBBB", "m3u", 0, {})
    db.close()
    db = DB(tmp_path / "v.db", CIPHER)
    assert {s["label"] for s in db.list_sources()} == {"enc:v1:AAAA", "enc:v1:BBBB"}
    assert channels_unchanged(plain(db)["channels"], before["channels"])
    assert [tuple(r.values()) for r in plain(db)["runs"]] == before["runs"]


def test_new_data_never_reaches_the_disk_in_clear(tmp_path):
    db = DB(tmp_path / "a.db", CIPHER)
    db.add_source("s", URL, "m3u", 1, {"portal": URL, "mac": MAC})
    db.add_channels("s", [{"name": f"x {MAC}", "url": URL}])
    db.add_run("s", "STREAM_TESTED", 1.0, {**NEW, "probes": [{"url": URL}]})
    assert leaks(tmp_path) == []
    assert db.get_channels("s")[0]["url"] == URL and db.get_source("s")["label"] == URL


def test_ciphertext_is_bound_to_its_place_and_detects_changes(tmp_path):
    db = DB(tmp_path / "a.db", CIPHER)
    for sid in "ab":
        db.add_source(sid, sid, "m3u", 1, {})
        db.add_channels(sid, [{"name": "c", "url": URL}])
    one, two = (r[0] for r in db.connection.execute("SELECT url FROM channels"))
    assert one != two                             # same text, different ciphertext
    db.connection.execute("UPDATE channels SET url=? WHERE source_id='b'", (one,))
    with pytest.raises(VaultError):
        db.get_channels("b")


# ---------- key file ----------
def test_key_file_is_private_and_never_replaced(tmp_path):
    p = tmp_path / "k" / "secret.key"
    first = create_key(p)
    if os.name == "posix":
        assert stat.S_IMODE(p.stat().st_mode) == 0o600
    assert load_key(p).key_id == first.key_id
    with pytest.raises(FileExistsError):
        create_key(p)
    for junk in ("", "hello", "ключ", p.read_text()[:-6]):
        p.write_text(junk, encoding="utf-8")
        with pytest.raises(VaultError):
            load_key(p)


def test_key_inside_the_project_is_refused(tmp_path):
    for bad in (str(ROOT / "data" / "secret.key"), "secret.key"):
        (tmp_path / "c.yaml").write_text(json.dumps({"security": {"key_file": bad}}))
        with pytest.raises(ValueError, match="key_file"):
            load_config(tmp_path / "c.yaml")


def test_wrong_key_is_refused_without_changes(old):
    DB(old, CIPHER).close()
    raw = content(old)
    with pytest.raises(VaultError, match="different key"):
        DB(old, Cipher(b"\x08" * 32))
    assert content(old) == raw


def test_lost_key_stops_the_app_instead_of_making_a_new_one(live, tmp_path):
    srv = live()
    srv.close()
    key = tmp_path / "keys" / "secret.key"
    key.unlink()
    raw = (tmp_path / "test.db").read_bytes()
    r = subprocess.run([sys.executable, "run.py", "--revoke-all-devices"], cwd=ROOT,
                       env={**os.environ, "IPTV_INTELLIGENCE_CONFIG": str(tmp_path / "config.yaml")},
                       capture_output=True, text=True, timeout=30)
    assert r.returncode != 0 and "is missing" in r.stderr and "Traceback" not in r.stderr
    assert not key.exists() and (tmp_path / "test.db").read_bytes() == raw


# ---------- backup and restore ----------
@pytest.fixture()
def full(old):
    db = DB(old, CIPHER)
    db.add_run("s", "STREAM_TESTED", 40.0, NEW)
    db.archive_source("t")
    return db


def test_backup_restores_on_another_computer(full, tmp_path):
    blob = encrypt_backup(full.snapshot(), passphrase=PASS)
    assert not any(s in blob for s in SECRETS)
    (tmp_path / "other").mkdir()
    other = DB(tmp_path / "other" / "o.db", Cipher(b"\x09" * 32))
    other.add_source("mine", "Mine", "m3u", 0, {})
    copy = other.replace_content(restorable_content(decrypt_backup(blob, passphrase=PASS)))
    assert plain(other) == plain(full)
    assert [r["trust"] for r in other.list_runs("s")].count("LEGACY_UNTRUSTED") == 4
    assert leaks(tmp_path / "other") == []
    # What was there before the restore is in the safety copy.
    kept = restorable_content(decrypt_backup(copy.read_bytes(), device_key=other.cipher))
    assert [s["label"] for s in kept["sources"]] == ["Mine"]


def test_bad_backups_are_refused(full):
    blob = encrypt_backup(full.snapshot(), passphrase=PASS)
    with pytest.raises(BackupError, match="Wrong passphrase"):
        decrypt_backup(blob, passphrase=PASS + "x")
    with pytest.raises(BackupError, match="needs its passphrase"):
        decrypt_backup(blob)
    for damaged in (blob[:-1], blob[:200] + bytes([blob[200] ^ 1]) + blob[201:],
                    blob.replace(b'"created_at": ', b'"created_at": 1', 1)):
        with pytest.raises(BackupError):
            decrypt_backup(damaged, passphrase=PASS)
    for junk in (b"", b"IPTVBAK1\n", b"IPTVBAK1\n[]\n", b"IPTVBAK1\n{}\n", b"SQLite format 3\0"):
        with pytest.raises(BackupError, match="not an IPTV"):
            decrypt_backup(junk, passphrase=PASS)
    with pytest.raises(BackupError, match="at least"):
        encrypt_backup(b"", passphrase="short")
    # Correctly encrypted, but not one of our databases.
    for data in (b"", b"junk" * 500):
        with pytest.raises(BackupError):
            restorable_content(data)


def test_backup_never_contains_devices_or_foreign_objects(full):
    full.connection.executescript(
        "CREATE TABLE IF NOT EXISTS devices(x); ")
    c = sqlite3.connect(":memory:")
    c.deserialize(full.snapshot())
    tables = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert "devices" not in tables
    c.execute("CREATE TRIGGER evil AFTER INSERT ON channels BEGIN DELETE FROM sources; END")
    c.commit()
    full.replace_content(restorable_content(c.serialize()))
    names = {r[0] for r in full.connection.execute("SELECT name FROM sqlite_master")}
    assert "evil" not in names and "devices" in names


def test_failed_restore_changes_nothing(full, monkeypatch):
    before = plain(full)
    wanted = restorable_content(full.snapshot())
    wanted["runs"][-1] = {**wanted["runs"][-1], "source_id": "missing"}
    with pytest.raises(sqlite3.IntegrityError):
        full.replace_content(wanted)
    assert plain(full) == before


def test_backup_and_restore_over_http(client):
    from app.main import db, jobs
    sid = client.post("/api/sources/import", data={
        "label": "bk", "playlist_text": URL}).json()["source_id"]
    assert client.post("/api/backup", json={"passphrase": "short"}).status_code == 400
    r = client.post("/api/backup", json={"passphrase": PASS})
    assert r.status_code == 200 and not any(s in r.content for s in SECRETS)
    client.delete(f"/api/sources/{sid}")
    client.delete(f"/api/archive/{sid}")
    before = plain(db)

    def restore(blob, pw):
        return client.post("/api/restore", files={"file": ("b", blob)}, data={"passphrase": pw})
    assert restore(r.content, "wrong passphrase").status_code == 400
    assert restore(b"junk", PASS).status_code == 400
    jobs.busy, real = (lambda: True), jobs.busy
    try:
        assert restore(r.content, PASS).status_code == 409
    finally:
        del jobs.busy
    assert plain(db) == before and db.get_source(sid) is None
    ok = restore(r.content, PASS)
    assert ok.status_code == 200 and "/" not in ok.json()["safety_copy"]
    assert db.get_channels(sid)[0]["url"] == URL
    assert client.get("/api/auth/devices").status_code == 200      # still paired


def test_backup_needs_a_paired_device(client):
    from fastapi.testclient import TestClient
    from app.main import app
    c = TestClient(app, base_url="http://127.0.0.1:8000")
    assert c.post("/api/backup", json={"passphrase": PASS}).status_code == 401
    assert c.post("/api/restore", files={"file": ("b", b"x")}).status_code == 401


def test_decrypted_backup_opens_in_v020(full, tmp_path):
    """The way back: v0.2.0 needs a readable file with its own tables."""
    blob = tmp_path / "b.iptvbak"
    blob.write_bytes(encrypt_backup(full.snapshot(), passphrase=PASS))
    out = tmp_path / "plain.db"
    backup.write_private(out, decrypt_backup(blob.read_bytes(), passphrase=PASS))
    c = sqlite3.connect(out)
    assert c.execute("SELECT url FROM channels LIMIT 1").fetchone()[0] == URL
    assert c.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 5
    with pytest.raises(FileExistsError):
        backup.write_private(out, b"")


def test_command_line_backup_and_restore(live, tmp_path):
    srv = live()
    c = srv.pair()
    c.post("/api/sources/import", data={"label": "cli", "playlist_text": URL})
    srv.close()
    (tmp_path / "out").mkdir()
    bk, dec = tmp_path / "out" / "b.iptvbak", tmp_path / "decrypted.db"

    def run(*args, typed=""):
        # On Windows getpass reads the console itself, which a test cannot type into.
        start = ["run.py"] if os.name == "posix" else ["-c", (
            "import getpass, runpy; getpass.getpass = lambda prompt: input();"
            "runpy.run_path('run.py', run_name='__main__')")]
        return subprocess.run(
            [sys.executable, *start, *map(str, args)], cwd=ROOT, input=typed,
            env={**os.environ, "IPTV_INTELLIGENCE_CONFIG": str(tmp_path / "config.yaml")},
            capture_output=True, text=True, timeout=30, start_new_session=True)
    r = run("--backup", bk, typed=f"{PASS}\nother\n")
    assert r.returncode != 0 and "do not match" in r.stderr and not bk.exists()
    assert run("--backup", bk, typed=f"{PASS}\n{PASS}\n").returncode == 0
    assert leaks(tmp_path) == []
    r = run("--backup", bk, typed=f"{PASS}\n{PASS}\n")
    assert r.returncode != 0 and "already exists" in r.stderr
    r = run("--restore", bk, typed="wrong passphrase\n")
    assert r.returncode != 0 and "Wrong passphrase" in r.stderr and "Traceback" not in r.stderr
    r = run("--restore", bk, typed=PASS + "\n")
    assert r.returncode == 0 and "Restored 1 source(s)" in r.stdout, r.stderr
    # The safety copy made by that restore needs no passphrase on this computer.
    copy, = (tmp_path / "backups").iterdir()
    assert run("--restore", copy).returncode == 0
    r = run("--decrypt-backup", bk, dec, typed=PASS + "\n")
    assert r.returncode == 0 and "NOT encrypted" in r.stdout
    assert content(dec)["channels"][0][3] == URL


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="needs node + playwright")
def test_backup_and_restore_in_a_real_browser(live, tmp_path):
    srv = live()
    script = """
const {chromium, devices} = require('playwright');
(async () => {
  const [base, pin, file, url, pass] = process.argv.slice(1);
  const b = await chromium.launch();
  const p = await (await b.newContext({...devices['Pixel 7']})).newPage();
  const errors = []; p.on('pageerror', e => errors.push(e.message));
  p.on('dialog', d => d.accept());
  await p.goto(base); await p.fill('[name=pin]', pin); await p.click('button');
  await p.waitForSelector('#ranking', {state: 'attached'});
  await p.evaluate(async u => { const f = new FormData(); f.append('label', 'Keep');
    f.append('playlist_text', u); await fetch('/api/sources/import', {method:'POST', body:f}); }, url);
  await p.click('[data-tab=devices]');
  const fill = (a, c) => p.fill('#backupForm [name=passphrase]', a)
    .then(() => p.fill('#backupForm [name=repeat]', c));
  let downloads = 0; p.on('download', () => downloads++);
  await fill(pass, pass + 'x'); await p.click('#backupForm button');
  await p.waitForTimeout(300); const mismatch = downloads;
  await fill(pass, pass);
  const [d] = await Promise.all([p.waitForEvent('download'), p.click('#backupForm button')]);
  await d.saveAs(file);
  await p.evaluate(async () => { const s = (await (await fetch('/api/dashboard')).json()).sources[0].source_id;
    await fetch('/api/sources/' + s, {method:'DELETE'}); await fetch('/api/archive/' + s, {method:'DELETE'}); });
  await p.setInputFiles('#restoreForm [name=file]', file);
  await p.fill('#restoreForm [name=passphrase]', pass);
  const wide = await p.evaluate(() => document.documentElement.scrollWidth > innerWidth);
  await p.screenshot({path: file + '.png'});
  await p.click('#restoreForm button');
  await p.waitForFunction(() => document.body.innerText.includes('Restored 1 sources'));
  const labels = await p.evaluate(async () => (await (await fetch('/api/dashboard')).json()).sources.map(s => s.label));
  console.log(JSON.stringify({mismatch, name: d.suggestedFilename(), labels, wide, errors}));
  await b.close();
})().catch(e => { console.error(e); process.exit(1); });
"""
    f = tmp_path / "dl.iptvbak"
    out = subprocess.run([NODE, "-e", script, srv.base, srv.pin(), str(f), URL, PASS],
                         capture_output=True, text=True, timeout=50)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    assert res["name"].endswith(".iptvbak") and res["labels"] == ["Keep"]
    assert (res["mismatch"], res["wide"], res["errors"]) == (0, False, [])
    assert not any(s in f.read_bytes() for s in SECRETS)
