"""Regression tests: authentication, sessions, Host/Origin, XSS, leaks, limits."""
import asyncio
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.analysis.benchmark as bench
from app.auth import AuthManager, LockedOut
from app.crypto import Cipher
from app.database import DB
from app.main import app, auth, cfg, db
from app.models import ProbeResult, TestStatus
from app.redact import redact_text, redact_url, sanitize

CIPHER = Cipher(b"\x07" * 32)

BASE = "http://127.0.0.1:8000"
SECRETS = ("USER77", "PASS77", "TOKEN77")
STREAM = "http://USER77:PASS77@h.test:8080/live/USER77/PASS77/1.ts?token=TOKEN77"


def assert_clean(text):
    for s in SECRETS:
        assert s not in text, f"{s} leaked in: ...{text[max(0, text.index(s) - 60):][:120]}"


# --- authentication ---

def test_every_route_requires_pairing():
    anon = TestClient(app, base_url=BASE, follow_redirects=False)
    public = {"/login", "/api/health", "/api/auth/login"}
    checked = 0
    for route in app.routes:
        for method in getattr(route, "methods", None) or ["GET"]:
            path = re.sub(r"\{\w+\}", "x", route.path)
            if path in public or method == "HEAD":
                continue
            r = anon.request(method, path)
            assert r.status_code == (303 if path == "/" else 401), (method, path)
            checked += 1
    assert checked >= 18
    assert anon.get("/static/app.js").status_code == 401
    assert anon.get("/login").status_code == 200


def test_cookie_flags_and_single_use_pin():
    pin = auth.current_pin
    c = TestClient(app, base_url=BASE)
    r = c.post("/api/auth/login", json={"pin": pin, "device_name": "a"})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    assert "secure" not in cookie            # plain http
    assert TestClient(app, base_url=BASE).post(
        "/api/auth/login", json={"pin": pin}).status_code == 401
    https = TestClient(app, base_url="https://127.0.0.1:8000")
    r = https.post("/api/auth/login", json={"pin": auth.current_pin})
    assert "secure" in r.headers["set-cookie"].lower()


def test_revocation_and_logout(client):
    other = TestClient(app, base_url=BASE)
    other.post("/api/auth/login", json={"pin": auth.current_pin, "device_name": "lost phone"})
    dev = other.get("/api/auth/devices").json()["current"]
    assert client.delete(f"/api/auth/devices/{dev}").status_code == 200
    assert other.get("/api/dashboard").status_code == 401
    assert client.get("/api/dashboard").status_code == 200
    token = client.cookies["iptv_session"]
    client.post("/api/auth/logout")
    assert client.get("/api/dashboard", headers={"Cookie": f"iptv_session={token}"}).status_code == 401


class Clock:
    now = 1_000_000.0

    def __call__(self):
        return self.now


@pytest.fixture()
def mgr(tmp_path):
    clock = Clock()
    m = AuthManager(DB(tmp_path / "a.db", CIPHER).connection, session_days=30, idle_days=7, clock=clock)
    return m, clock


def test_absolute_and_idle_expiry(mgr):
    m, clock = mgr
    t = m.pair(m.current_pin, "d", "ip")
    clock.now += 7 * 86400 + 1
    assert m.device_for(t) is None and m.list_devices() == []
    t = m.pair(m.current_pin, "d", "ip")
    for _ in range(9):                       # used every 3 days: 27 days in
        clock.now += 3 * 86400
        assert m.device_for(t)
    clock.now += 3 * 86400 + 1               # past 30 days
    assert m.device_for(t) is None


def test_pin_lockout_and_rotation(mgr):
    m, clock = mgr
    for _ in range(5):
        assert m.pair("wrong", "d", "1.1.1.1") == ""
    with pytest.raises(LockedOut):           # even the right PIN is refused
        m.pair(m.current_pin, "d", "1.1.1.1")
    clock.now += 901
    assert m.pair(m.current_pin, "d", "1.1.1.1")
    first = m.current_pin
    for i in range(30):                      # spread over many addresses
        m.pair("wrong", "d", f"2.2.2.{i}")
    assert m.current_pin != first


def test_token_is_stored_hashed_and_survives_restart(tmp_path):
    a = DB(tmp_path / "a.db", CIPHER)
    m = AuthManager(a.connection)
    t = m.pair(m.current_pin, "d", "ip")
    a.close()
    assert t.encode() not in (tmp_path / "a.db").read_bytes()
    assert AuthManager(DB(tmp_path / "a.db", CIPHER).connection).device_for(t)


# --- Host / Origin ---

def test_foreign_host_refused(client):
    for host in ("evil.example", "127.0.0.1.evil.example", "evil@127.0.0.1", ""):
        assert client.get("/api/dashboard", headers={"Host": host}).status_code == 400, host
    for host in ("192.168.1.20:8000", "localhost:8000", "[::1]:8000"):
        assert client.get("/api/health", headers={"Host": host}).status_code == 200, host


def test_cross_origin_requests_refused_even_with_a_session(client):
    before = len(db.list_sources())
    form = {"label": "x", "playlist_text": "http://h.test/1"}
    for h in ({"Origin": "https://evil.example"}, {"Origin": "null"},
              {"Origin": "http://127.0.0.1:9999"}, {"Sec-Fetch-Site": "cross-site"},
              {"Sec-Fetch-Site": "same-site"}):
        assert client.post("/api/sources/import", data=form, headers=h).status_code == 403, h
    assert len(db.list_sources()) == before
    r = client.post("/api/sources/import", data=form,
                    headers={"Origin": BASE, "Sec-Fetch-Site": "same-origin"})
    assert r.status_code == 200
    client.delete(f"/api/sources/{r.json()['source_id']}")


# --- credential leakage ---

@pytest.mark.parametrize("text", [
    STREAM, "opening 'http://h.test/live/USER77/PASS77/1.ts' failed",
    "h.test:8080/live/USER77/PASS77/1.ts", "get.php?username=USER77&password=PASS77",
    "USER77:PASS77@h.test/x", r"http:\/\/h.test\/live\/USER77\/PASS77", "http://h.test:bad/USER77"])
def test_redaction(text):
    once = redact_text(text)
    assert_clean(once)
    assert redact_text(once) == once


def test_redaction_macs_and_harmless_text():
    assert "79" not in redact_text("mac 00:1A:79:AA:AA:01 / 00-1A-79-AA-AA-01")
    for s in ("BBC News HD", "News/Sports", "12:30:45", "00:1A:**:**:**:01", "24/7 Music"):
        assert redact_text(s) == s
    assert redact_url("https://h.test:8443/a") == "https://h.test:8443/***"
    assert sanitize({"http://h.test/a": 1, "http://h.test/b": 2}) == {"http://h.test/***": 3}


def test_redaction_is_fast_on_hostile_input():
    t0 = time.monotonic()
    for s in ("a" * 200_000, "!" * 200_000, "a." * 100_000, "a@" * 100_000, "00:" * 70_000):
        redact_text(s)
    assert time.monotonic() - t0 < 5


def test_no_credentials_in_any_output(client, monkeypatch, caplog):
    async def fake(ch, *_):
        return ProbeResult(url=ch.url, name=ch.name, status=TestStatus.STREAM_TESTED,
                           time_to_first_frame_s=1, avg_bitrate_kbps=5000, height=720,
                           playback_errors=0, error=f"failed opening {ch.url}")
    monkeypatch.setattr(bench, "_probe_channel", fake)
    # No #EXTINF line, so the channel name falls back to the URL as well.
    r = client.post("/api/sources/import", data={
        "label": f"mine {STREAM}", "playlist_text": f"{STREAM}\n#EXTINF:-1 group-title=\"{STREAM}\",B\n{STREAM}2"})
    sid = r.json()["source_id"]
    texts = [r.text, client.post(f"/api/sources/{sid}/benchmark/sync", json={}).text]
    # A run written by v0.2.0 still holds raw URLs; it must be masked when read.
    db.connection.execute(
        "INSERT INTO runs(source_id,created_at,status,score,result_json) VALUES(?,?,?,?,?)",
        (sid, time.time(), "STREAM_TESTED", 50.0, json.dumps({
            "label": "old", "score": 50.0, "status": "STREAM_TESTED", "metrics": {},
            "probes": [{"url": STREAM, "error": STREAM}]})))
    db.connection.commit()
    texts += [client.get(p).text for p in (
        "/api/dashboard", "/api/sources", f"/api/sources/{sid}/channels",
        f"/api/sources/{sid}/history", "/api/export?format=json", "/api/export?format=csv")]
    assert "h.test:8080/***" in client.get("/api/export?format=json").text
    jid = client.post(f"/api/sources/{sid}/benchmark", json={}).json()["job_id"]
    texts.append(client.get(f"/api/jobs/{jid}/events").text)
    assert "job_done" in texts[-1]
    texts.append(client.get(f"/api/jobs/{jid}").text)
    texts.append(client.post("/api/sources/import_url", data={"url": STREAM}).text)   # 422
    texts.append(client.post("/api/inventory", data={
        "text": f"PORTAL : {STREAM}\nMAC : 00:1A:79:AA:AA:01"}).text)
    for t in texts:
        assert_clean(t)
    assert "AA:AA" not in texts[-1]
    # The stored history itself was not rewritten.
    assert db.latest_run(sid) and any(
        "USER77" in (row["result_json"] or "") for row in
        db.connection.execute("SELECT result_json FROM runs WHERE source_id=?", (sid,)))
    client.delete(f"/api/sources/{sid}")


def test_validation_errors_do_not_echo_input(client):
    r = client.post("/api/sources/import_url", data={"label": "x", "url": STREAM + "a" * 5000})
    assert r.status_code == 422 and "url" in r.json()["detail"]
    assert_clean(r.text)


def test_log_file_is_redacted_including_tracebacks():
    import logging
    log = logging.getLogger("iptv_intelligence")
    try:
        raise RuntimeError(f"cannot open {STREAM}")
    except RuntimeError:
        log.exception("marker-line %s", STREAM)
    text = cfg.log_file.read_text(encoding="utf-8")
    assert "marker-line" in text and "RuntimeError" in text
    assert_clean(text)


def test_pdf_and_csv_formula():
    from app import export
    rows = [{"label": '=HYPERLINK("http://x")', "metrics": {}}, {"label": STREAM, "metrics": {}}]
    csv_text = export.to_csv(rows)
    assert "\"'=HYPERLINK" in csv_text
    assert_clean(csv_text)
    assert export.to_pdf(rows).startswith(b"%PDF")


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_database_and_log_are_owner_only():
    for p in (cfg.db_path, cfg.log_file):
        assert oct(os.stat(p).st_mode)[-3:] == "600"


# --- limits ---

def test_upload_limit(client):
    big = b"#" * (cfg.security.max_upload_bytes + 1)
    assert client.post("/api/sources/import", data={"label": "x"},
                       files={"file": ("a.m3u", big)}).status_code == 413

    def chunks():                            # no Content-Length
        for _ in range(11):
            yield b"#" * (1024 * 1024)
    r = client.post("/api/sources/import", content=chunks(),
                    headers={"Content-Type": "application/x-www-form-urlencoded"})
    assert r.status_code == 413


# --- SSE ---

def test_sse_loses_no_event_and_stops_on_revocation(monkeypatch):
    import app.jobs as jobs_mod
    monkeypatch.setattr(jobs_mod, "HEARTBEAT_SECONDS", 0.05)
    m = jobs_mod.JobManager(db, cfg)

    async def run():
        job = jobs_mod.Job("s", None)
        job.status = "running"
        job.history = [{"type": "a"}, {"type": "b"}]
        ok = [True]
        g = m.subscribe(job, authorized=lambda: ok[0])
        got = [await anext(g)]
        await m._emit(job, {"type": "during-replay"})
        got += [await anext(g), await anext(g)]
        ok[0] = False
        with pytest.raises(StopAsyncIteration):      # idle stream, no new event
            await asyncio.wait_for(anext(g), 2)
        assert not job.subscribers
        return got
    got = asyncio.run(run())
    assert [json.loads(x[6:])["type"] for x in got] == ["a", "b", "during-replay"]


# --- XSS ---

def test_csp_blocks_inline_script(client):
    for path in ("/", "/login", "/api/dashboard"):
        csp = client.get(path).headers["content-security-policy"]
        assert "script-src 'self'" in csp and "unsafe-inline" not in csp


NODE = shutil.which("node")
HAS_PLAYWRIGHT = bool(NODE) and subprocess.run(
    [NODE, "-e", "require('playwright')"], capture_output=True).returncode == 0


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="needs node + playwright")
@pytest.mark.parametrize("bypass_csp", [False, True])
def test_xss_in_a_real_browser(live, bypass_csp):
    """bypass_csp=True switches CSP off, proving that escaping works on its own."""
    srv = live()
    c = srv.pair("importer")
    for label in ('<img src=x onerror="window.PWNED=1">', '"><svg onload="window.PWNED=1">'):
        assert c.post("/api/sources/import", data={
            "label": label, "playlist_text": "http://h.test/1"}).status_code == 200
    script = Path(__file__).with_name("xss_check.js")
    out = subprocess.run([NODE, str(script), srv.base, srv.pin(), str(bypass_csp).lower()],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    assert res["pwned"] is False and res["injected"] == 0
    assert res["labelsShown"] == 2 and res["compared"] == 2 and res["devices"] == 2


# --- whole application, real process ---

def test_live_app_end_to_end(live, serve, hls):
    media, internal = serve(folder=hls), serve()
    srv = live(allow=[f"127.0.0.1:{media.port}"])
    c = srv.pair()
    clip = hls / "clip.mp4"
    playlist = "\n".join(["#EXTM3U",
        "#EXTINF:-1,good", f"{media.base}/USER77/PASS77/s.m3u8",
        "#EXTINF:-1,internal", f"{internal.base}/USER77/PASS77/admin",
        "#EXTINF:-1,file", str(clip), "#EXTINF:-1,dead", "http://127.0.0.1:1/USER77/PASS77"])
    sid = c.post("/api/sources/import", data={"label": "e2e", "playlist_text": playlist}).json()["source_id"]
    jid = c.post(f"/api/sources/{sid}/benchmark", json={}).json()["job_id"]
    body = c.get(f"/api/jobs/{jid}/events").text
    done = {e["name"]: e["status"] for e in
            (json.loads(ln[6:]) for ln in body.splitlines() if ln.startswith("data: "))
            if e["type"] == "channel_done"}
    assert done == {"good": "STREAM_TESTED", "internal": "NOT_TESTED",
                    "file": "NOT_TESTED", "dead": "NOT_TESTED"}
    assert internal.hits == []
    c.post("/api/sources/import_url", data={"label": "x", "url": f"{media.base}/USER77/PASS77/s.m3u8"})
    log = (srv.folder / "test.log").read_text(encoding="utf-8")
    assert "url-import ok" in log
    for t in (body, log, srv.output, c.get("/api/export?format=json").text):
        assert_clean(t)
    assert not re.search(r"PIN .*\d{4}", log)


def test_whole_app_over_https(live, tmp_path):
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "2",
                    "-subj", "/CN=127.0.0.1", "-keyout", "k.pem", "-out", "c.pem"],
                   cwd=tmp_path, check=True, capture_output=True)
    srv = live(server={"ssl_certfile": str(tmp_path / "c.pem"),
                       "ssl_keyfile": str(tmp_path / "k.pem")})
    c = srv.pair()
    cookie, = c.cookies.jar
    assert cookie.secure                          # never sent over plain HTTP
    form = {"label": "tls", "playlist_text": "http://h.test/1"}
    assert c.post("/api/sources/import", headers={"Origin": srv.base}, data=form).status_code == 200
    assert c.post("/api/sources/import", headers={"Origin": "https://evil.test"},
                  data=form).status_code == 403
