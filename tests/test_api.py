"""HTTP-level integration tests via FastAPI TestClient.

Note: TestClient runs the event loop in a worker thread, where asyncio cannot
reap real ffprobe subprocesses. These tests therefore substitute a fast fake
probe to exercise the HTTP / job / SSE wiring. Real ffprobe runs are covered
by the main-thread asyncio tests in test_jobs.py and test_core.py, and by the
app running under uvicorn.
"""
import time

import pytest
from fastapi.testclient import TestClient

import app.analysis.benchmark as bench
from app.main import app
from app.models import ProbeResult, TestStatus

client = TestClient(app)

M3U_FAKE = ("#EXTM3U\n"
            "#EXTINF:-1 group-title=\"News\",A\n/tmp/no-such-a.mp4\n"
            "#EXTINF:-1 group-title=\"Sports\",B\n/tmp/no-such-b.mp4\n")


@pytest.fixture()
def fast_probe(monkeypatch):
    async def fake(ch, cfg):
        return ProbeResult(url=ch.url, status=TestStatus.STREAM_TESTED,
                           time_to_first_frame_s=1.2, avg_bitrate_kbps=6000,
                           width=1920, height=1080, fps=50.0,
                           video_codec="h264", audio_codec="aac",
                           playback_errors=0, buffering_events=0)
    monkeypatch.setattr(bench, "_probe_with_retries", fake)


def test_import_then_live_job_completes(fast_probe):
    r = client.post("/api/sources/import",
                    data={"label": "Job Test", "playlist_text": M3U_FAKE})
    sid = r.json()["source_id"]

    job = client.post(f"/api/sources/{sid}/benchmark", json={"sample_size": 2}).json()
    jid = job["job_id"]
    assert job["status"] in ("pending", "running")

    status, result = None, None
    for _ in range(80):
        snap = client.get(f"/api/jobs/{jid}").json()
        status = snap["status"]
        result = snap.get("result")
        if status in ("completed", "cancelled", "failed"):
            break
        time.sleep(0.1)
    assert status == "completed"
    assert result is not None
    assert result["status"] == "STREAM_TESTED"
    assert result["score"] is not None and result["score"] > 0

    # SSE replay after completion includes terminal events.
    with client.stream("GET", f"/api/jobs/{jid}/events") as s:
        body = "".join(chunk for chunk in s.iter_text())
    assert "job_start" in body and "job_done" in body

    client.delete(f"/api/sources/{sid}")


def test_url_import_blocks_metadata_endpoint():
    r = client.post("/api/sources/import_url",
                    data={"label": "bad", "url": "http://169.254.169.254/latest/"})
    assert r.status_code == 400
    assert "Blocked" in r.json()["detail"] or "Fetch failed" in r.json()["detail"]


def test_url_import_rejects_non_http_scheme():
    r = client.post("/api/sources/import_url",
                    data={"label": "bad", "url": "file:///etc/passwd"})
    assert r.status_code == 400
