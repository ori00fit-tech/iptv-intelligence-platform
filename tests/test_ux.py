"""What the user is told when something goes wrong, and use from a phone."""
import json
import os
import socket
import subprocess
from pathlib import Path

import pytest

import run
from app import __version__
from app.analysis import probe as probe_module
from app.main import db, jobs
from app.models import TestStatus
from app.net.policy import NetworkPolicy
from tests.test_history import OLD
from tests.test_security_network import allow, probe
from tests.test_security_web import HAS_PLAYWRIGHT, NODE


@pytest.mark.parametrize("status,body,expected", [
    (401, b"", "Login refused"), (403, b"", "Access refused"), (404, b"", "no longer exists"),
    (456, b"", "4xx"), (503, b"", "5xx"), (200, b"<html>expired</html>", "not with playable video")])
def test_failures_are_explained(serve, status, body, expected):
    srv = serve({"/x.ts": (status, {}, body)})
    r = probe(f"{srv.base}/x.ts", allow(srv))
    assert r.status == TestStatus.TEST_FAILED and expected in r.error, r.error


def test_our_own_proxy_is_not_reported_as_a_server_error(serve):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    r = probe(f"http://127.0.0.1:{port}/x.ts", NetworkPolicy.from_config(True, [f"127.0.0.1:{port}"]))
    assert "may be offline" in r.error and "5xx" not in r.error
    internal = serve()
    srv = serve({"/x.ts": (302, {"Location": f"{internal.base}/admin"}, b"")})
    r = probe(f"{srv.base}/x.ts", allow(srv))
    assert "this app blocks" in r.error and "403" not in r.error
    assert internal.hits == []


def test_without_ffmpeg_nothing_is_recorded(client, monkeypatch):
    sid = client.post("/api/sources/import", data={
        "label": "nf", "playlist_text": "http://h.test/1"}).json()["source_id"]
    assert client.get("/api/dashboard").json()["problems"] == []
    monkeypatch.setattr(probe_module.shutil, "which", lambda name: None)
    for path in ("benchmark", "benchmark/sync"):
        r = client.post(f"/api/sources/{sid}/{path}", json={})
        assert r.status_code == 503 and "FFmpeg was not found" in r.json()["detail"]
    assert len(client.get("/api/dashboard").json()["problems"]) == 1
    assert db.count_runs(sid) == 0 and not jobs.busy()
    client.delete(f"/api/sources/{sid}")


def test_past_result_shows_its_channels_without_credentials(client):
    ids = [client.post("/api/sources/import", data={
        "label": n, "playlist_text": "http://h.test/1"}).json()["source_id"] for n in "ab"]
    secret = "http://h.test/live/USER77/PASS77/1.ts"
    db.connection.execute("INSERT INTO runs(source_id,created_at,result_json) VALUES(?,?,?)",
                          (ids[0], 1, json.dumps({**OLD, "probes": [{"name": secret, "error": secret}]})))
    run_id = db.list_runs(ids[0])[0]["id"]
    r = client.get(f"/api/sources/{ids[0]}/history/{run_id}")
    assert r.json()["trust"] == "LEGACY_UNTRUSTED" and len(r.json()["channels"]) == 1
    assert "PASS77" not in r.text
    assert client.get(f"/api/sources/{ids[1]}/history/{run_id}").status_code == 404
    for sid in ids:
        client.delete(f"/api/sources/{sid}")


def test_address_for_the_phone_is_usable_or_absent():
    ip = run._lan_ip()
    assert ip is None or (socket.inet_aton(ip) and not ip.startswith("127."))


@pytest.mark.skipif(not HAS_PLAYWRIGHT, reason="needs node + playwright")
def test_phone(live, serve, hls):
    def slow(h):
        import time
        time.sleep(3)
        h.send_error(503)
    srv = serve({"/gone.ts": (404, {}, b""), "/slow.ts": slow}, folder=hls)
    app = live([f"127.0.0.1:{srv.port}"], online=True)
    playlist = "#EXTM3U\n" + "".join(
        f"#EXTINF:-1 group-title=\"News\",{n}\n{srv.base}/{f}\n" for n, f in (
            ("Gone channel", "gone.ts"), ("Slow channel", "slow.ts"),
            ("Good channel with quite a long name HD", "s.m3u8")))
    out = subprocess.run(
        [NODE, str(Path(__file__).with_name("ux_check.js")), app.base, app.pin(), playlist,
         str(app.pid), os.environ.get("UX_SHOTS", ""),
         f"{srv.base}/s.m3u8\n{srv.base}/gone.ts"],       # a batch of two URLs
        capture_output=True, text=True, timeout=55)
    assert out.returncode == 0, out.stderr
    res = json.loads(out.stdout)
    assert "Reachable" in res["health"] and "2 checked" in res["health"]   # batch summary
    assert res["cutImport"] == []                                          # no overflow
    assert res["resumed"] >= 1 and res["replayed"] == 3      # reopened, nothing shown twice
    assert res["cutLive"] == res["cutDetails"] == res["cutDash"] == res["cutCompare"] == res["cutHist"] == []
    assert "Monitoring" in res["monitor"]       # health status is on the dashboard
    assert "Best source for each channel" in res["best"]
    assert "availability" in res["summary"]     # history digest is shown
    a = res["a11y"]                              # tabs follow the ARIA pattern
    assert a["focused"] == "tab-import" and a["selected"] == "true" and a["shown"]
    assert a["ring"] not in (None, "none")       # keyboard focus is visible
    assert "no longer exists" in res["details"] and "240p" in res["details"]
    assert "Is it still running" in res["offline"]
    assert res["version"] == "v" + __version__ and res["errors"] == []
