"""Per-source history summary and resource-limit exposure (A5.3)."""
import pytest

from app.config import load_config
from app.crypto import Cipher
from app.database import DB
from app.monitor import status
from app.selection import Selection
from app.service import (build_and_store_result, chosen_for, history_summary, import_playlist)
from tests.test_channels import U, good, m3u
from tests.test_monitor import FakeDB, FakeJobs, cfg as mon_cfg

CFG = load_config()
NOW = 1_800_000_000.0
DAY = 86400


@pytest.fixture()
def db(tmp_path):
    return DB(tmp_path / "q.db", Cipher(b"\x07" * 32))


def _store(db, sid, chosen, monkeypatch, day, **kw):
    import app.service as service
    monkeypatch.setattr(service.time, "time", lambda: NOW - day * DAY)
    probes = [good(c, **kw) for c in chosen.channels]
    build_and_store_result(db, CFG, sid, probes, chosen)


def test_summary_digests_availability_and_scores(db, monkeypatch):
    sid = import_playlist(db, "S", m3u(("A", U + "1.ts"), ("B", U + "2.ts")))["source_id"]
    chosen = chosen_for(db, sid, Selection())
    # Three scored runs with distinct quality (best oldest, middle newest) and
    # one that produced no score (all channels failed).
    _store(db, sid, chosen, monkeypatch, 20, height=1080, avg_bitrate_kbps=8000)   # best
    _store(db, sid, chosen, monkeypatch, 15, height=360, avg_bitrate_kbps=900)     # worst
    _store(db, sid, chosen, monkeypatch, 10, height=720, avg_bitrate_kbps=3000)    # latest/middle
    import app.service as service
    monkeypatch.setattr(service.time, "time", lambda: NOW - 5 * DAY)
    build_and_store_result(db, CFG, sid, [], chosen)        # empty -> no score

    monkeypatch.setattr(service.time, "time", lambda: NOW)
    s = history_summary(db, CFG, sid)
    sc = s["score"]
    assert s["runs"] == 4 and s["scored_runs"] == 3
    assert s["availability"] == round(3 / 4, 3)
    assert sc["best"] > sc["latest"] > sc["worst"]          # pins newest-first ordering
    assert sc["worst"] <= sc["average"] <= sc["best"]
    assert s["span_days"] > 0 and s["last_status"] is not None


def test_summary_never_exposes_a_stream_address(db, monkeypatch):
    sid = import_playlist(db, "S", m3u(("A", "http://host.test/secret/u/p/1.ts")))["source_id"]
    chosen = chosen_for(db, sid, Selection())
    _store(db, sid, chosen, monkeypatch, 3, height=1080, avg_bitrate_kbps=8000)
    import app.service as service
    monkeypatch.setattr(service.time, "time", lambda: NOW)
    blob = repr(history_summary(db, CFG, sid))
    assert "host.test" not in blob and "/u/p/" not in blob and ".ts" not in blob


def test_summary_of_a_source_without_scores(db, monkeypatch):
    sid = import_playlist(db, "S", m3u(("A", U + "1.ts")))["source_id"]
    chosen = chosen_for(db, sid, Selection())
    import app.service as service
    monkeypatch.setattr(service.time, "time", lambda: NOW)
    build_and_store_result(db, CFG, sid, [], chosen)
    s = history_summary(db, CFG, sid)
    assert s["scored_runs"] == 0 and s["availability"] == 0.0
    assert s["score"]["best"] is None and s["trend"] is None


class _Runs:
    """A db stub exposing just list_runs, to pin which rows the summary counts."""
    def __init__(self, rows):
        self._rows = rows

    def list_runs(self, sid, limit=200, offset=0):
        return self._rows


def test_summary_excludes_partial_and_legacy_runs(monkeypatch):
    import app.service as service
    monkeypatch.setattr(service.time, "time", lambda: NOW)
    rows = [
        {"created_at": NOW - 2 * DAY, "status": "STREAM_TESTED", "score": 80.0,
         "trust": "TRUSTED", "about": None},
        {"created_at": NOW - 4 * DAY, "status": "STREAM_TESTED", "score": 70.0,
         "trust": "TRUSTED", "about": None},
        {"created_at": NOW - 1 * DAY, "status": "STREAM_TESTED", "score": 10.0,
         "trust": "TRUSTED", "about": "Sports"},            # partial (group) run
        {"created_at": NOW - 1 * DAY, "status": "STREAM_TESTED", "score": 10.0,
         "trust": "LEGACY_UNTRUSTED", "about": None},       # legacy run
    ]
    s = history_summary(_Runs(rows), CFG, "sid")
    assert s["runs"] == 2 and s["scored_runs"] == 2
    assert s["score"]["worst"] == 70.0 and s["score"]["best"] == 80.0   # the 10.0 rows ignored


def test_summary_endpoint(client):
    # Any source id: with none present the API 404s, which the client knows.
    r = client.get("/api/sources/does-not-exist/summary")
    assert r.status_code == 404


def test_status_exposes_resource_limits():
    jobs = FakeJobs()
    db = FakeDB({})
    s = status(db, mon_cfg(enabled=True), jobs)
    assert set(s["limits"]) == {"max_concurrency", "repeats", "timeout_seconds", "sample_seconds"}
    assert s["limits"]["max_concurrency"] >= 1
