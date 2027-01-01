"""Configuration loading and validation."""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from .crypto import default_key_path
from .net.policy import NetworkPolicy
from .redact import RedactingFormatter

_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class BenchmarkConfig:
    sample_seconds: float = 8.0
    timeout_seconds: float = 20.0
    max_concurrency: int = 1
    repeats: int = 3
    min_valid_repeats: int = 2
    repeat_pause_seconds: float = 1.0
    playback_buffer_seconds: float = 2.0
    user_agent: str = "IPTV-Intelligence/1.0"

    def validate(self) -> None:
        if not (self.sample_seconds > 0 and self.timeout_seconds > 0
                and self.playback_buffer_seconds > 0 and self.repeat_pause_seconds >= 0
                and self.max_concurrency >= 1 and self.repeats >= 1
                and self.min_valid_repeats >= 1):
            raise ValueError("benchmark settings must be positive")


@dataclass
class ChannelScoringConfig:
    """How one channel is scored from its recent tests."""
    weights: dict[str, float] = field(default_factory=lambda: {
        "stability": 0.40, "stream_startup": 0.25, "resolution": 0.20, "bitrate": 0.15})
    window_days: int = 30
    fresh_days: int = 7
    max_tests: int = 20
    min_tests: int = 2
    medium_tests: int = 3
    high_tests: int = 6

    def validate(self) -> None:
        known = {"stability", "stream_startup", "resolution", "bitrate"}
        if set(self.weights) != known or not all(w >= 0 for w in self.weights.values()) \
                or abs(sum(self.weights.values()) - 1) > 1e-6:
            raise ValueError(f"scoring.channel.weights must be {', '.join(sorted(known))}, "
                             "none negative, and sum to 1.0")
        if not 1 <= self.min_tests <= self.medium_tests <= self.high_tests <= self.max_tests:
            raise ValueError("scoring.channel needs 1 <= min_tests <= medium_tests <= "
                             "high_tests <= max_tests")
        if not 1 <= self.fresh_days <= self.window_days:
            raise ValueError("scoring.channel needs 1 <= fresh_days <= window_days")


@dataclass
class ScoringConfig:
    weights: dict[str, float] = field(default_factory=dict)
    references: dict[str, float] = field(default_factory=dict)
    min_coverage: float = 0.7
    min_channels: int = 3
    channel: ChannelScoringConfig = field(default_factory=ChannelScoringConfig)

    def validate(self) -> None:
        self.channel.validate()
        if not 0 < self.min_coverage <= 1 or self.min_channels < 1:
            raise ValueError("scoring.min_coverage must be in (0, 1] and min_channels >= 1")
        total = sum(self.weights.values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(
                f"scoring.weights must sum to 1.0, got {total:.4f}. "
                f"Weights: {self.weights}"
            )


@dataclass
class SecurityConfig:
    session_days: float = 30.0
    idle_days: float = 7.0
    allowed_hosts: list[str] = field(default_factory=list)
    max_upload_bytes: int = 10 * 1024 * 1024
    key_file: Path = field(default_factory=default_key_path)


@dataclass
class MonitorConfig:
    """Optional periodic re-benchmarking. Off by default; when on it is bounded
    so it never floods the network or crowds out a manual run."""
    enabled: bool = False
    interval_minutes: float = 360.0     # how often a pass wakes up
    stale_hours: float = 24.0           # a source is due only if its last run is older
    max_sources_per_pass: int = 3       # cap on how many sources one pass may test
    sample_size: int | None = None      # channels per source; None means the source's default

    def validate(self) -> None:
        if self.interval_minutes < 1 or self.stale_hours < 0 or self.max_sources_per_pass < 1:
            raise ValueError("monitor needs interval_minutes >= 1, stale_hours >= 0, "
                             "max_sources_per_pass >= 1")
        if self.sample_size is not None and self.sample_size < 1:
            raise ValueError("monitor.sample_size must be >= 1 or absent")


@dataclass
class OnlineConfig:
    """Online portal health check. Off by default: no URL is contacted for a
    health check until this is explicitly enabled. It is a read-only reachability
    diagnostic (DNS, TLS, HTTP status, latency) — never a portal/Stalker/MAC
    checker."""
    enabled: bool = False
    timeout_seconds: float = 10.0
    max_redirects: int = 4
    max_concurrency: int = 2          # how many URLs a batch check runs at once
    max_urls: int = 25                # cap on URLs per batch (no aggressive scanning)

    def validate(self) -> None:
        if self.timeout_seconds <= 0 or self.max_redirects < 0:
            raise ValueError("online needs timeout_seconds > 0 and max_redirects >= 0")
        if self.max_concurrency < 1 or self.max_urls < 1:
            raise ValueError("online needs max_concurrency >= 1 and max_urls >= 1")


@dataclass
class ChannelTestConfig:
    """Controlled availability testing of imported channels. Off by default: no
    stream is contacted until this is explicitly enabled. It classifies each URL
    (available / unavailable / auth required / timeout / unknown) with a low,
    bounded concurrency and a hard cap — never continuous, never a scanner. When
    verify_media is on and ffprobe is present, it confirms valid media without
    downloading or retaining content; an HTTP success alone stays UNKNOWN."""
    enabled: bool = False
    http_timeout_seconds: float = 10.0
    probe_timeout_seconds: float = 8.0
    verify_media: bool = True          # use ffprobe to confirm media (no retention)
    max_concurrency: int = 2           # streams tested at once (keep low)
    max_urls: int = 200                # strict cap on URLs tested in one run
    retry_limit: int = 1               # extra tries on an inconclusive result only
    max_redirects: int = 4

    def validate(self) -> None:
        if self.http_timeout_seconds <= 0 or self.probe_timeout_seconds <= 0:
            raise ValueError("channel_test needs positive timeouts")
        if self.max_concurrency < 1 or self.max_urls < 1:
            raise ValueError("channel_test needs max_concurrency >= 1 and max_urls >= 1")
        if self.retry_limit < 0 or self.max_redirects < 0:
            raise ValueError("channel_test needs retry_limit >= 0 and max_redirects >= 0")


@dataclass
class Config:
    host: str = "0.0.0.0"
    port: int = 8000
    db_path: Path = _ROOT / "data" / "iptv_intelligence.db"
    benchmark: BenchmarkConfig = field(default_factory=BenchmarkConfig)
    scoring: ScoringConfig = field(default_factory=ScoringConfig)
    monitor: MonitorConfig = field(default_factory=MonitorConfig)
    online: OnlineConfig = field(default_factory=OnlineConfig)
    channel_test: ChannelTestConfig = field(default_factory=ChannelTestConfig)
    log_level: str = "INFO"
    log_file: Path = _ROOT / "data" / "iptv_intelligence.log"
    mask_sensitive: bool = True
    security: SecurityConfig = field(default_factory=SecurityConfig)
    network: NetworkPolicy = field(default_factory=NetworkPolicy)
    ssl_certfile: str | None = None
    ssl_keyfile: str | None = None


def _resolve(path_str: str) -> Path:
    p = Path(path_str)
    return p if p.is_absolute() else _ROOT / p


def _key_path(value: str | None) -> Path:
    path = Path(value).expanduser() if value else default_key_path()
    if not path.is_absolute():
        raise ValueError("security.key_file must be an absolute path")
    if _ROOT.resolve() in path.resolve().parents:
        raise ValueError("security.key_file must be outside the project folder, or a copy "
                         "of the folder would contain both the data and its key")
    return path


def load_config(path: str | Path | None = None) -> Config:
    """Load config.yaml, falling back to defaults for missing keys."""
    path = path or os.environ.get("IPTV_INTELLIGENCE_CONFIG")
    cfg_path = Path(path) if path else _ROOT / "config.yaml"
    raw: dict[str, Any] = {}
    if cfg_path.exists():
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}

    server = raw.get("server", {})
    db = raw.get("database", {})
    bench = raw.get("benchmark", {})
    scoring = raw.get("scoring", {})
    logcfg = raw.get("logging", {})
    privacy = raw.get("privacy", {})
    sec = raw.get("security") or {}
    mon = raw.get("monitor") or {}
    onl = raw.get("online") or {}
    cht = raw.get("channel_test") or {}
    net = raw.get("network") or {}
    allow_private = net.get("allow_private_targets", False)
    if not isinstance(allow_private, bool):
        raise ValueError("network.allow_private_targets must be true or false")

    cfg = Config(
        host=server.get("host", "0.0.0.0"),
        port=int(server.get("port", 8000)),
        db_path=_resolve(db.get("path", "data/iptv_intelligence.db")),
        benchmark=BenchmarkConfig(
            sample_seconds=float(bench.get("sample_seconds", 8)),
            timeout_seconds=float(bench.get("timeout_seconds", 20)),
            max_concurrency=int(bench.get("max_concurrency", 1)),
            repeats=int(bench.get("repeats", 3)),
            min_valid_repeats=int(bench.get("min_valid_repeats", 2)),
            repeat_pause_seconds=float(bench.get("repeat_pause_seconds", 1)),
            playback_buffer_seconds=float(bench.get("playback_buffer_seconds", 2)),
            user_agent=bench.get("user_agent", "IPTV-Intelligence/1.0"),
        ),
        scoring=ScoringConfig(
            weights=scoring.get("weights", {}),
            references=scoring.get("references", {}),
            min_coverage=float(scoring.get("min_coverage", 0.7)),
            min_channels=int(scoring.get("min_channels", 3)),
            channel=ChannelScoringConfig(**(scoring.get("channel") or {})),
        ),
        log_level=logcfg.get("level", "INFO"),
        log_file=_resolve(logcfg.get("file", "data/iptv_intelligence.log")),
        mask_sensitive=bool(privacy.get("mask_sensitive", True)),
        security=SecurityConfig(
            session_days=float(sec.get("session_days", 30)),
            idle_days=float(sec.get("idle_days", 7)),
            allowed_hosts=[str(h) for h in (sec.get("allowed_hosts") or [])],
            key_file=_key_path(sec.get("key_file")),
            max_upload_bytes=int(float(sec.get("max_upload_mb", 10)) * 1024 * 1024),
        ),
        monitor=MonitorConfig(
            enabled=bool(mon.get("enabled", False)),
            interval_minutes=float(mon.get("interval_minutes", 360)),
            stale_hours=float(mon.get("stale_hours", 24)),
            max_sources_per_pass=int(mon.get("max_sources_per_pass", 3)),
            sample_size=(None if mon.get("sample_size") in (None, "")
                         else int(mon.get("sample_size"))),
        ),
        online=OnlineConfig(
            enabled=bool(onl.get("enabled", False)),
            timeout_seconds=float(onl.get("timeout_seconds", 10)),
            max_redirects=int(onl.get("max_redirects", 4)),
            max_concurrency=int(onl.get("max_concurrency", 2)),
            max_urls=int(onl.get("max_urls", 25)),
        ),
        channel_test=ChannelTestConfig(
            enabled=bool(cht.get("enabled", False)),
            http_timeout_seconds=float(cht.get("http_timeout_seconds", 10)),
            probe_timeout_seconds=float(cht.get("probe_timeout_seconds", 8)),
            verify_media=bool(cht.get("verify_media", True)),
            max_concurrency=int(cht.get("max_concurrency", 2)),
            max_urls=int(cht.get("max_urls", 200)),
            retry_limit=int(cht.get("retry_limit", 1)),
            max_redirects=int(cht.get("max_redirects", 4)),
        ),
        network=NetworkPolicy.from_config(
            allow_private, net.get("allowed_private_targets") or []),
        ssl_certfile=server.get("ssl_certfile"),
        ssl_keyfile=server.get("ssl_keyfile"),
    )
    cfg.scoring.validate()
    cfg.benchmark.validate()
    cfg.monitor.validate()
    cfg.online.validate()
    cfg.channel_test.validate()
    cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.log_file.parent.mkdir(parents=True, exist_ok=True)
    return cfg


def restrict_to_owner(path: Path) -> None:
    """Owner-only file permissions (POSIX; Windows relies on the profile ACL)."""
    if os.name == "posix":
        os.chmod(path, 0o600)


def setup_logging(cfg: Config) -> logging.Logger:
    logger = logging.getLogger("iptv_intelligence")
    if logger.handlers:
        return logger
    logger.setLevel(getattr(logging, cfg.log_level.upper(), logging.INFO))
    fmt = RedactingFormatter(logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
    ))
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    try:
        fh = logging.FileHandler(cfg.log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
        restrict_to_owner(cfg.log_file)
    except OSError:
        pass
    return logger
