"""Cross-source comparison: which source serves each shared channel best."""
import json

import pytest

from app.analysis.compare import compare_sources
from app.config import load_config
from app.crypto import Cipher
from app.database import DB
from app.models import Channel
from app.selection import Selection
from app.service import (build_and_store_result, channels_for, chosen_for,
                         compare_sources_across, import_playlist)
from tests.test_channels import U, good, m3u

CFG = load_config()


def src(sid, label, *channels):
    """channels: (name, score, [confidence], [category])."""
    out = []
    for c in channels:
        name, score = c[0], c[1]
        out.append({"name": name, "score": score,
                    "confidence": c[2] if len(c) > 2 else None,
                    "category": c[3] if len(c) > 3 else None})
    return {"source_id": sid, "label": label, "channels": out}


# ---------- the pure comparison ----------

def test_shared_channel_reports_each_source_and_the_best():
    r = compare_sources([src("s1", "Alpha", ("beIN Sports 1", 80.0)),
                         src("s2", "Beta", ("beIN Sports 1", 55.0))])
    assert r["shared"] == 1
    ch = r["channels"][0]
    assert ch["display"] == "beIN Sports 1"
    assert [e["source_id"] for e in ch["sources"]] == ["s1", "s2"]   # best first
    assert ch["best"] == {"source_id": "s1", "label": "Alpha", "score": 80.0}
    assert ch["spread"] == 25.0
    assert r["summary"] == [{"source_id": "s1", "label": "Alpha", "wins": 1}]


def test_a_channel_in_one_source_only_is_not_compared():
    r = compare_sources([src("s1", "A", ("BBC One", 70.0), ("Only Here", 90.0)),
                         src("s2", "B", ("BBC One", 60.0))])
    assert [c["display"] for c in r["channels"]] == ["BBC One"]      # "Only Here" dropped


def test_name_is_normalized_across_sources():
    r = compare_sources([src("s1", "A", ("  beIN   SPORTS 1 ", 50.0)),
                         src("s2", "B", ("bein sports 1", 40.0))])
    assert r["shared"] == 1 and r["channels"][0]["sources"][0]["score"] == 50.0


def test_unscored_source_takes_part_but_wins_nothing():
    r = compare_sources([src("s1", "A", ("CNN", None)),
                         src("s2", "B", ("CNN", 42.0))])
    ch = r["channels"][0]
    assert ch["best"] == {"source_id": "s2", "label": "B", "score": 42.0}
    assert ch["spread"] is None                      # only one source is scored
    assert [e["score"] for e in ch["sources"]] == [42.0, None]   # unscored sorts last


def test_all_unscored_has_no_best_and_no_fabricated_zero():
    r = compare_sources([src("s1", "A", ("MTV", None)), src("s2", "B", ("MTV", None))])
    ch = r["channels"][0]
    assert ch["best"] is None and ch["spread"] is None
    assert all(e["score"] is None for e in ch["sources"])
    assert r["summary"] == []


def test_duplicate_name_in_one_source_keeps_its_best():
    r = compare_sources([src("s1", "A", ("ESPN", 30.0), ("ESPN", 75.0)),
                         src("s2", "B", ("ESPN", 50.0))])
    ch = r["channels"][0]
    assert ch["best"] == {"source_id": "s1", "label": "A", "score": 75.0}


def test_widest_gap_leads():
    r = compare_sources([
        src("s1", "A", ("Close", 61.0), ("Wide", 90.0)),
        src("s2", "B", ("Close", 59.0), ("Wide", 20.0))])
    assert [c["display"] for c in r["channels"]] == ["Wide", "Close"]   # spread 70 before 2


# ---------- wired to stored data ----------

@pytest.fixture()
def db(tmp_path):
    return DB(tmp_path / "q.db", Cipher(b"\x07" * 32))


@pytest.fixture()
def cfg1():
    """One stored test is enough to score a channel, so the fixtures stay small."""
    c = load_config()
    c.scoring.channel.min_tests = 1
    return c


def store(db, cfg, label, host, name_scores):
    """Import a source of named channels and store one benchmark per channel,
    with the chosen score (a higher bitrate/startup makes a higher score)."""
    text = m3u(*[(name, f"http://{host}/live/u/p/{i}.ts") for i, (name, _) in enumerate(name_scores)])
    sid = import_playlist(db, label, text)["source_id"]
    chosen = chosen_for(db, sid, Selection())
    by_name = dict(name_scores)
    probes = []
    for c in chosen.channels:
        if by_name[c.name] == "bad":
            probes.append(good(c, time_to_first_frame_s=8.0, avg_bitrate_kbps=500,
                               height=240, rebuffer_ratio=0.1))
        else:
            probes.append(good(c))        # perfect
    build_and_store_result(db, cfg, sid, probes, chosen)
    return sid


def test_compare_across_two_stored_sources(db, cfg1):
    store(db, cfg1, "Fast", "a.test", [("beIN 1", "good"), ("CNN", "good"), ("SoloFast", "good")])
    store(db, cfg1, "Slow", "b.test", [("beIN 1", "bad"), ("CNN", "bad"), ("SoloSlow", "good")])
    r = compare_sources_across(db, cfg1)
    shared = {c["display"]: c for c in r["channels"]}
    assert set(shared) == {"beIN 1", "CNN"}          # the solo channels are not compared
    assert shared["beIN 1"]["best"]["label"] == "Fast"
    assert shared["beIN 1"]["sources"][0]["score"] > shared["beIN 1"]["sources"][1]["score"]
    assert r["summary"][0] == {"source_id": shared["beIN 1"]["best"]["source_id"],
                               "label": "Fast", "wins": 2}


def test_comparison_never_exposes_a_stream_address(db, cfg1):
    store(db, cfg1, "WithSecret", "a.test", [("beIN 1", "good")])
    store(db, cfg1, "Other", "b.test", [("beIN 1", "bad")])
    import json
    blob = json.dumps(compare_sources_across(db, cfg1))
    assert "u/p" not in blob and "a.test" not in blob and ".ts" not in blob


def test_compare_endpoint_is_reachable(client):
    r = client.get("/api/compare")
    assert r.status_code == 200
    body = r.json()
    assert set(body) >= {"channels", "shared", "summary"}
    assert isinstance(body["channels"], list)


# ---------- A4.2: new metrics and the comparison section in reports ----------

def test_reports_carry_the_new_benchmark_metrics():
    from app import export
    row = {"label": "a", "metrics": {"avg_ttfb_s": 0.4, "avg_decode_delay_s": 0.1,
                                     "avg_longest_stall_s": 2.0, "avg_recoveries": 1.0}}
    head, line = export.to_csv([row]).splitlines()[:2]
    got = dict(zip(head.split(","), line.split(",")))
    assert got["avg_ttfb_s"] == "0.4" and got["avg_decode_delay_s"] == "0.1"
    assert got["avg_longest_stall_s"] == "2.0" and got["avg_recoveries"] == "1.0"
    # A run from before these existed shows UNKNOWN, never a fabricated number.
    old = export.to_csv([{"label": "b", "metrics": {"avg_startup_s": 1.0}}]).splitlines()[1]
    assert dict(zip(head.split(","), old.split(",")))["avg_ttfb_s"] == "UNKNOWN"


def test_json_report_includes_the_comparison():
    from app import export
    comparison = {"channels": [{"display": "beIN 1", "best": {"label": "Fast", "score": 90.0},
                                "spread": 30.0}], "shared": 1, "summary": []}
    out = json.loads(export.to_json([{"label": "Fast", "metrics": {}}], comparison))
    assert out["comparison"]["channels"][0]["display"] == "beIN 1"
    # Without a comparison the key is simply absent (old behavior unchanged).
    assert "comparison" not in json.loads(export.to_json([{"label": "x", "metrics": {}}]))


def test_pdf_renders_with_a_comparison():
    from app import export
    comparison = {"channels": [{"display": "beIN 1", "best": {"label": "Fast", "score": 90.0},
                                "spread": 30.0}], "shared": 1, "summary": []}
    assert export.to_pdf([{"label": "Fast", "metrics": {}}], comparison).startswith(b"%PDF")


def test_export_endpoint_serves_json_with_comparison(client):
    r = client.get("/api/export?format=json")
    assert r.status_code == 200
    assert "comparison" in r.json()
    assert client.get("/api/export?format=pdf").content.startswith(b"%PDF")


def test_score_source_aggregates_the_new_metrics():
    from app.analysis.scoring import score_source
    from app.models import ProbeResult, SourceResult, TestStatus

    def probe(**kw):
        return ProbeResult(url="x", status=TestStatus.STREAM_TESTED, repeats_done=3, repeats_ok=3,
                           time_to_first_frame_s=1.0, avg_bitrate_kbps=5000, height=1080,
                           rebuffer_ratio=0.0, interruptions=0, playback_errors=0, **kw)
    src = score_source(SourceResult(source_id="s", label="S", channels_total=2),
                       [probe(ttfb_s=0.4, decode_delay_s=0.2, longest_stall_s=2.0, recoveries=1),
                        probe(ttfb_s=0.6, decode_delay_s=0.4, longest_stall_s=0.0, recoveries=0)],
                       CFG.scoring, breadth=False)
    m = src.metrics
    assert m["avg_ttfb_s"] == 0.5 and m["avg_decode_delay_s"] == 0.3
    assert m["avg_longest_stall_s"] == 1.0 and m["avg_recoveries"] == 0.5
