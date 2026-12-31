"""Degradation and availability alerts, derived from stored run history (A5.1)."""
import time

import pytest

from app.analysis.alerts import source_alerts
from app.config import load_config
from app.crypto import Cipher
from app.database import DB
from app.selection import Selection
from app.service import (build_and_store_result, chosen_for, import_playlist, quality_alerts)
from tests.test_channels import U, good, m3u

CFG = load_config()
NOW = 1_800_000_000.0
DAY = 86400


def run(days_ago, score, status="STREAM_TESTED", trust="TRUSTED", about=None):
    return {"created_at": NOW - days_ago * DAY, "score": score, "status": status,
            "trust": trust, "about": about}


def kinds(runs):
    return {a["kind"] for a in source_alerts(runs, NOW)}


# ---------- the pure alert logic ----------

def test_a_clear_quality_drop_is_flagged():
    before = [run(d, 90.0) for d in (40, 35, 30, 25, 20)]      # older: good
    recent = [run(d, 50.0) for d in (5, 4, 3, 2, 1)]           # last week: worse
    a = source_alerts(recent + before, NOW)
    drop = next(x for x in a if x["kind"] == "quality_drop")
    assert drop["recent"] == 50.0 and drop["before"] == 90.0


def test_steady_quality_is_not_flagged():
    runs = [run(d, 88.0) for d in (40, 35, 30, 25, 20, 5, 4, 3, 2, 1)]
    assert "quality_drop" not in kinds(runs)


def test_too_little_history_yields_no_alert():
    runs = [run(2, 80.0), run(1, 40.0)]                        # far fewer than needed
    assert source_alerts(runs, NOW) == []


def test_availability_drop_is_flagged():
    before = [run(d, 80.0) for d in (40, 35, 30, 25)]          # used to deliver a score
    recent = [run(d, None, status="TEST_FAILED") for d in (5, 4, 3, 2)]
    assert "availability_drop" in kinds(recent + before)


def test_latest_unscored_run_flags_no_result():
    runs = [run(1, None, status="INCOMPLETE"), run(3, 80.0), run(5, 82.0)]
    a = source_alerts(runs, NOW)
    assert any(x["kind"] == "no_result" and x["status"] == "INCOMPLETE" for x in a)


def test_partial_and_untrusted_runs_are_ignored():
    # Good trusted full-source history only. The recent week holds *only* partial
    # (group) runs and legacy runs with low scores: enough that, were they not
    # filtered out, they would fake a quality and availability drop.
    good_hist = [run(d, 85.0) for d in (40, 35, 30, 25, 20, 15, 12, 10)]
    partial = [run(d, 10.0, about="Sports") for d in (6.0, 5.0, 4.0, 3.0)]
    legacy = [run(d, 10.0, trust="LEGACY_UNTRUSTED") for d in (2.9, 1.9, 0.9, 0.4)]
    assert kinds(good_hist + partial + legacy) == set()


# ---------- wired to a real database ----------

@pytest.fixture()
def db(tmp_path):
    return DB(tmp_path / "q.db", Cipher(b"\x07" * 32))


def test_quality_alerts_reads_history(db, monkeypatch):
    import app.service as service
    sid = import_playlist(db, "S", m3u(("A", U + "1.ts"), ("B", U + "2.ts")))["source_id"]
    chosen = chosen_for(db, sid, Selection())
    # Store several dated runs: good in the past, poor this week.
    clock = [NOW - 30 * DAY]
    monkeypatch.setattr(service.time, "time", lambda: clock[0])
    for day, kw in [(30, {}), (25, {}), (20, {}), (15, {}),
                    (5, dict(height=240, avg_bitrate_kbps=400, time_to_first_frame_s=9.0,
                             rebuffer_ratio=0.2)),
                    (4, dict(height=240, avg_bitrate_kbps=400, time_to_first_frame_s=9.0,
                             rebuffer_ratio=0.2)),
                    (3, dict(height=240, avg_bitrate_kbps=400, time_to_first_frame_s=9.0,
                             rebuffer_ratio=0.2)),
                    (2, dict(height=240, avg_bitrate_kbps=400, time_to_first_frame_s=9.0,
                             rebuffer_ratio=0.2))]:
        clock[0] = NOW - day * DAY
        probes = [good(c, **({"height": 1080, "avg_bitrate_kbps": 8000} if not kw else kw))
                  for c in chosen.channels]
        build_and_store_result(db, CFG, sid, probes, chosen)
    monkeypatch.setattr(service.time, "time", lambda: NOW)
    report = quality_alerts(db, CFG)
    assert report["count"] >= 1
    mine = next(s for s in report["sources"] if s["source_id"] == sid)
    assert "quality_drop" in {a["kind"] for a in mine["alerts"]}


def test_alerts_endpoint_is_reachable(client):
    r = client.get("/api/alerts")
    assert r.status_code == 200
    body = r.json()
    assert set(body) >= {"sources", "count"} and isinstance(body["sources"], list)
