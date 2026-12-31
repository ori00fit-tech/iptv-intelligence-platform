"""Tests for the live benchmark job manager and control."""
import asyncio

from app.analysis.benchmark import JobControl
from app.config import load_config
from app.crypto import Cipher
from app.database import DB
from app.jobs import JobManager


def _make_db(tmp_path):
    db = DB(tmp_path / "t.db", Cipher.generate())
    sid = "src1"
    db.add_source(sid, "Fast Fail Feed", "m3u", 3, {
        "categories": {"News": 3}, "languages": {"English": 3}, "countries": {}})
    # Non-existent local files -> ffprobe fails fast, no network needed.
    db.add_channels(sid, [
        {"name": f"ch{i}", "url": f"/tmp/does-not-exist-{i}.mp4",
         "category": "News", "country": None, "language": "English",
         "group_title": "News"} for i in range(3)])
    return db, sid


def test_jobcontrol_states():
    c = JobControl()
    assert not c.paused and not c.cancelled
    c.pause(); assert c.paused
    c.resume(); assert not c.paused
    c.cancel(); assert c.cancelled


def test_job_runs_to_completion(tmp_path):
    db, sid = _make_db(tmp_path)
    cfg = load_config()

    async def run():
        mgr = JobManager(db, cfg)
        job = mgr.start(sid, sample_size=3)
        await asyncio.wait_for(job.task, timeout=60)
        return job

    job = asyncio.run(run())
    assert job.status == "completed"
    types = [e["type"] for e in job.history]
    assert "job_start" in types
    assert "job_done" in types
    assert types.count("channel_done") == 3
    last_done = [e for e in job.history if e["type"] == "channel_done"][-1]
    assert last_done["done"] == 3
    assert last_done["total"] == 3


def test_sse_replays_history_after_completion(tmp_path):
    db, sid = _make_db(tmp_path)
    cfg = load_config()

    async def run():
        mgr = JobManager(db, cfg)
        job = mgr.start(sid, sample_size=2)
        await asyncio.wait_for(job.task, timeout=60)
        chunks = []
        async for piece in mgr.subscribe(job):
            chunks.append(piece)
        return chunks

    chunks = asyncio.run(run())
    joined = "".join(chunks)
    assert "job_start" in joined
    assert "job_done" in joined
    assert joined.strip().endswith("__end__" + '"}')  # terminal sentinel


def test_cancel_before_start_yields_cancelled_or_completed(tmp_path):
    db, sid = _make_db(tmp_path)
    cfg = load_config()

    async def run():
        mgr = JobManager(db, cfg)
        job = mgr.start(sid, sample_size=3)
        mgr.cancel(job.id)                 # cancel immediately
        await asyncio.wait_for(job.task, timeout=60)
        return job

    job = asyncio.run(run())
    # Depending on timing some probes may finish, but it must terminate cleanly.
    assert job.status in ("cancelled", "completed")
    assert job.history[-1]["type"] == "__end__"
