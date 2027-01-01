"""Tests for the gated channel-availability runner and its endpoints.

Streams are local mocks; media verification is turned off here (verify_media) so
the HTTP classification is deterministic without generated media — media
verification itself is covered in test_availability.py.
"""
import asyncio

import pytest

from app.analysis.availability import Availability
from app.analysis.benchmark import JobControl
from app.net.policy import NetworkPolicy


def _allow(port):
    return NetworkPolicy.from_config(True, [f"127.0.0.1:{port}"])


def _playlist(port, paths):
    lines = ["#EXTM3U"]
    for i, p in enumerate(paths):
        lines += [f'#EXTINF:-1 tvg-id="c{i}",Channel {i}', f"http://127.0.0.1:{port}{p}"]
    return "\n".join(lines) + "\n"


def _import(client, port, paths):
    r = client.post("/api/sources/import",
                    data={"label": "T", "playlist_text": _playlist(port, paths)})
    assert r.status_code == 200, r.text
    return r.json()["source_id"]


def _enable(monkeypatch, port, **over):
    from app import main
    monkeypatch.setattr(main.cfg.channel_test, "enabled", True)
    monkeypatch.setattr(main.cfg.channel_test, "verify_media", False)
    monkeypatch.setattr(main.cfg.channel_test, "retry_limit", 0)
    monkeypatch.setattr(main.cfg, "network", _allow(port))
    for k, v in over.items():
        monkeypatch.setattr(main.cfg.channel_test, k, v)


# --- the gate ---

def test_sync_disabled_by_default(client, serve):
    srv = serve({"/ok": (200, {}, b"x")})
    sid = _import(client, srv.port, ["/ok"])
    r = client.post(f"/api/sources/{sid}/availability/sync")
    assert r.status_code == 503


def test_channel_test_info(client):
    r = client.get("/api/channel-test")
    assert r.status_code == 200
    body = r.json()
    assert body["enabled"] is False and "ffprobe" in body and body["max_concurrency"] == 2


# --- classification through the runner ---

def test_sync_classifies_mixed(client, serve, monkeypatch):
    srv = serve({"/ok": (200, {}, b"x"), "/auth": (401, {}, b""), "/denied": (403, {}, b"")})
    sid = _import(client, srv.port, ["/ok", "/auth", "/denied"])
    _enable(monkeypatch, srv.port)
    r = client.post(f"/api/sources/{sid}/availability/sync")
    assert r.status_code == 200
    d = r.json()
    assert d["total"] == 3 and d["tested"] == 3
    # 200 without media verification is UNKNOWN, never AVAILABLE.
    assert d["counts"][Availability.UNKNOWN.value] == 1
    assert d["counts"][Availability.AUTH_REQUIRED.value] == 2
    assert d["counts"][Availability.AVAILABLE.value] == 0


def test_sync_respects_url_cap(client, serve, monkeypatch):
    srv = serve({"/a": (200, {}, b"x"), "/b": (200, {}, b"x"), "/c": (200, {}, b"x")})
    sid = _import(client, srv.port, ["/a", "/b", "/c"])
    _enable(monkeypatch, srv.port, max_urls=2)
    d = client.post(f"/api/sources/{sid}/availability/sync").json()
    assert d["total"] == 2 and d["tested"] == 2           # capped, no mass scanning


def test_sync_masks_results(client, serve, monkeypatch):
    srv = serve({"/s": (200, {}, b"x")})
    # credentials live only in the stored URL, never echoed back
    text = (f'#EXTM3U\n#EXTINF:-1,Secret\n'
            f'http://user:secret@127.0.0.1:{srv.port}/s?token=abc123\n')
    sid = client.post("/api/sources/import", data={"label": "T", "playlist_text": text}).json()["source_id"]
    _enable(monkeypatch, srv.port)
    body = client.post(f"/api/sources/{sid}/availability/sync").text
    assert "secret" not in body and "abc123" not in body and "token" not in body


# --- job lifecycle (start + poll) ---

def test_job_runs_and_reports(client, serve, monkeypatch):
    srv = serve({"/ok": (200, {}, b"x"), "/auth": (401, {}, b"")})
    sid = _import(client, srv.port, ["/ok", "/auth"])
    _enable(monkeypatch, srv.port)
    job = client.post(f"/api/sources/{sid}/availability", json=None).json()
    jid = job["job_id"]
    for _ in range(100):
        snap = client.get(f"/api/avjobs/{jid}").json()
        if snap["status"] in ("completed", "cancelled", "failed"):
            break
    assert snap["status"] == "completed"
    assert snap["result"]["tested"] == 2


# --- cancellation (unit, via a pre-cancelled control) ---

def test_cancel_stops_before_testing(client, serve, monkeypatch):
    from app import main
    from app.service import availability_run
    srv = serve({"/a": (200, {}, b"x"), "/b": (200, {}, b"x")})
    sid = _import(client, srv.port, ["/a", "/b"])
    _enable(monkeypatch, srv.port)
    ctrl = JobControl()
    ctrl.cancel()
    res = asyncio.run(availability_run(main.db, main.cfg, sid, control=ctrl))
    assert res["cancelled"] is True and res["tested"] == 0
