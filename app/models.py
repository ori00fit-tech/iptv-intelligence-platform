"""Shared data models and status enums."""
from __future__ import annotations

from dataclasses import dataclass, field, asdict
from enum import Enum
from typing import Any, Optional

from .redact import sanitize


class TestStatus(str, Enum):
    """Explicit, never-fabricated result states (from the project spec)."""
    NOT_TESTED = "NOT_TESTED"
    SOURCE_REACHABLE = "SOURCE_REACHABLE"
    STREAM_TESTED = "STREAM_TESTED"
    EXPIRED = "EXPIRED"
    TEST_FAILED = "TEST_FAILED"
    LEGACY_UNTRUSTED = "LEGACY_UNTRUSTED"   # only v0.2.0 results exist
    INCOMPLETE = "INCOMPLETE"       # critical measurements missing -> no score


@dataclass
class Channel:
    name: str
    url: str
    category: str = "Uncategorized"
    country: Optional[str] = None
    language: Optional[str] = None
    tvg_id: Optional[str] = None
    logo: Optional[str] = None
    group_title: Optional[str] = None
    id: Optional[int] = None              # row id once stored

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class ProbeResult:
    """Raw measurement from a single stream probe. No fabrication: every
    numeric field stays None unless actually measured by ffprobe/ffmpeg."""
    url: str
    name: Optional[str] = None
    channel_id: Optional[int] = None
    status: TestStatus = TestStatus.NOT_TESTED
    connect_s: Optional[float] = None               # DNS + TCP connect
    time_to_first_frame_s: Optional[float] = None
    ttfb_s: Optional[float] = None                   # first request -> first media packet
    decode_delay_s: Optional[float] = None           # first media packet -> first frame
    avg_bitrate_kbps: Optional[float] = None
    width: Optional[int] = None
    height: Optional[int] = None
    fps: Optional[float] = None
    video_codec: Optional[str] = None
    audio_codec: Optional[str] = None
    container: Optional[str] = None
    # Per-repeat averages, so they can be fractional.
    buffering_events: Optional[float] = None        # stalls of a simulated player
    rebuffer_ratio: Optional[float] = None          # share of time spent stalled
    longest_stall_s: Optional[float] = None         # the single longest stall
    recoveries: Optional[float] = None              # stalls the player recovered from
    interruptions: Optional[float] = None           # missing media / broken transfer
    playback_errors: Optional[float] = None         # decode errors
    repeats_done: int = 0
    repeats_ok: int = 0
    stats: dict[str, dict[str, Any]] = field(default_factory=dict)
    unknown: dict[str, str] = field(default_factory=dict)   # metric -> reason
    error: Optional[str] = None

    def to_dict(self) -> dict[str, Any]:
        """Serialized form with credentials removed (stored and displayed)."""
        d = asdict(self)
        d["status"] = self.status.value
        return sanitize(d)


@dataclass
class SourceResult:
    """Aggregated result + score for one source (playlist / authorized feed)."""
    source_id: str
    label: str
    status: TestStatus = TestStatus.NOT_TESTED
    channels_total: int = 0
    channels_tested: int = 0
    channels_ok: int = 0
    categories: dict[str, int] = field(default_factory=dict)
    languages: dict[str, int] = field(default_factory=dict)
    countries: dict[str, int] = field(default_factory=dict)
    metrics: dict[str, Optional[float]] = field(default_factory=dict)
    subscores: dict[str, float] = field(default_factory=dict)
    score: Optional[float] = None
    notes: list[str] = field(default_factory=list)
    coverage: dict[str, Any] = field(default_factory=dict)
    stats: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Scores from the tested channels of one kind only (sports, Arabic, ...).
    groups: dict[str, dict[str, Any]] = field(default_factory=dict)
    # 2 = packet-level measurements (v0.2.1+). Results without this field come
    # from the unreliable v0.2.0 method.
    method: int = 2
    # Set only when the source has nothing newer than a v0.2.0 result.
    legacy: Optional[dict[str, Any]] = None

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["status"] = self.status.value
        return d
