"""Unit tests for parsing, categorization, inventory and scoring."""
from datetime import datetime

from app.parsers.m3u import parse_m3u_text, deduplicate
from app.parsers.inventory import parse_inventory_text, mask_mac
from app.categorize import classify_all, tally
from app.analysis.scoring import score_source
from app.config import ScoringConfig
from app.models import SourceResult, ProbeResult, TestStatus


M3U = """#EXTM3U
#EXTINF:-1 group-title="News" tvg-language="English",BBC News
http://example.test/bbc.m3u8
#EXTINF:-1 group-title="Football",beIN Sports 1
http://example.test/bein.m3u8
#EXTINF:-1 group-title="News",BBC News
http://example.test/bbc.m3u8
"""


def test_m3u_parse_and_dedup():
    chans = parse_m3u_text(M3U)
    assert len(chans) == 3
    unique, removed = deduplicate(chans)
    assert removed == 1
    assert len(unique) == 2
    assert unique[0].name == "BBC News"
    assert unique[0].group_title == "News"


def test_categorize():
    chans = classify_all(parse_m3u_text(M3U)[:2])
    cats = tally(chans, "category")
    assert "Football" in cats
    assert "News" in cats


def test_mask_mac():
    assert mask_mac("00:1A:79:AA:AA:01") == "00:1A:**:**:**:01"
    assert mask_mac("bad") == "**:**:**:**:**:**"


def test_inventory_offline():
    txt = """PORTAL : http://portal.test/c
IP : 1.2.3.4
MAC : 00:1A:79:AA:AA:01
Expired on : June 11, 2027, 1:37 am

PORTAL : http://portal.test/c
MAC : 00:1A:79:BB:BB:02
Expired on : November 20, 2020, 11:11 pm
"""
    inv = parse_inventory_text(txt, now=datetime(2026, 12, 30))
    assert inv["total_records"] == 2
    assert inv["single_portal"] is True
    assert inv["active"] == 1       # 2027 still active
    assert inv["expired"] == 1      # 2020 expired
    # No raw MAC leaks into output
    assert all("AA:01" not in r["mac_masked"] or r["mac_masked"].startswith("00:1A:**")
               for r in inv["records"])


def _probe(ok=True, **kw):
    p = ProbeResult(url="x", status=TestStatus.STREAM_TESTED if ok else TestStatus.TEST_FAILED)
    for k, v in kw.items():
        setattr(p, k, v)
    return p


def test_scoring_complete():
    cfg = ScoringConfig(
        weights={"source_reliability": 0.15, "stream_startup": 0.20,
                 "bitrate": 0.20, "resolution": 0.15, "stability": 0.20,
                 "coverage": 0.10},
        references={"startup_good_s": 1.5, "startup_bad_s": 8.0,
                    "bitrate_good_kbps": 8000, "bitrate_floor_kbps": 500,
                    "resolution_good_p": 1080},
    )
    cfg.validate()
    probes = [_probe(time_to_first_frame_s=1.5, avg_bitrate_kbps=8000, height=1080,
                     playback_errors=0, interruptions=0, rebuffer_ratio=0.0)] * 3
    src = SourceResult(source_id="s1", label="Good", channels_total=5,
                       categories={"News": 3, "Sports": 2},
                       languages={"English": 5})
    out = score_source(src, probes, cfg)
    assert out.status == TestStatus.STREAM_TESTED
    assert out.score is not None and out.score > 80


def test_scoring_incomplete_when_missing():
    cfg = ScoringConfig(
        weights={"source_reliability": 0.15, "stream_startup": 0.20,
                 "bitrate": 0.20, "resolution": 0.15, "stability": 0.20,
                 "coverage": 0.10},
        references={"startup_good_s": 1.5, "startup_bad_s": 8.0,
                    "bitrate_good_kbps": 8000, "bitrate_floor_kbps": 500,
                    "resolution_good_p": 1080},
    )
    # reachable but never actually stream-tested -> no critical metrics
    probes = [ProbeResult(url="x", status=TestStatus.SOURCE_REACHABLE)]
    src = SourceResult(source_id="s2", label="Partial", channels_total=5)
    out = score_source(src, probes, cfg)
    assert out.status == TestStatus.INCOMPLETE
    assert out.score is None
