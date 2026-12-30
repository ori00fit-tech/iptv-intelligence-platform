"""Configuration loading and validation."""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class BenchmarkConfig:
    sample_seconds: float = 8.0
    timeout_seconds: float = 20.0
    max_concurrency: int = 4
    retries: int = 1
    retry_backoff_seconds: float = 2.0
    user_agent: str = "IPTV-Intelligence/1.0"


@dataclass
class ScoringConfig:
    weights: dict[str, float] = field(default_factory=dict)
    references: dict[str, float] = field(default_factory=dict)

    def validate(self) -> None:
        total = sum(self.weights.values())
        if abs(total - 1.0) > 1e-6:
            raise ValueError(
                f"scoring.weights must sum to 1.0, got {total:.4f}. "
                f"Weights: {self.weights}"
            )


@dataclass
class Config:
    host: str = "0.0.0.0"
    port: int = 8000
    db_path: Path = _ROOT / "data" / "iptv_intelligence.db"
    benchmark: BenchmarkConfig = field(default_factory=BenchmarkConfig)
    scoring: ScoringConfig = field(default_factory=ScoringConfig)
    log_level: str = "INFO"
    log_file: Path = _ROOT / "data" / "iptv_intelligence.log"
    mask_sensitive: bool = True


def _resolve(path_str: str) -> Path:
    p = Path(path_str)
    return p if p.is_absolute() else _ROOT / p


def load_config(path: str | Path | None = None) -> Config:
    """Load config.yaml, falling back to defaults for missing keys."""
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

    cfg = Config(
        host=server.get("host", "0.0.0.0"),
        port=int(server.get("port", 8000)),
        db_path=_resolve(db.get("path", "data/iptv_intelligence.db")),
        benchmark=BenchmarkConfig(
            sample_seconds=float(bench.get("sample_seconds", 8)),
            timeout_seconds=float(bench.get("timeout_seconds", 20)),
            max_concurrency=int(bench.get("max_concurrency", 4)),
            retries=int(bench.get("retries", 1)),
            retry_backoff_seconds=float(bench.get("retry_backoff_seconds", 2)),
            user_agent=bench.get("user_agent", "IPTV-Intelligence/1.0"),
        ),
        scoring=ScoringConfig(
            weights=scoring.get("weights", {}),
            references=scoring.get("references", {}),
        ),
        log_level=logcfg.get("level", "INFO"),
        log_file=_resolve(logcfg.get("file", "data/iptv_intelligence.log")),
        mask_sensitive=bool(privacy.get("mask_sensitive", True)),
    )
    cfg.scoring.validate()
    cfg.db_path.parent.mkdir(parents=True, exist_ok=True)
    cfg.log_file.parent.mkdir(parents=True, exist_ok=True)
    return cfg


def setup_logging(cfg: Config) -> logging.Logger:
    logger = logging.getLogger("iptv_intelligence")
    if logger.handlers:
        return logger
    logger.setLevel(getattr(logging, cfg.log_level.upper(), logging.INFO))
    fmt = logging.Formatter(
        "%(asctime)s | %(levelname)-7s | %(name)s | %(message)s"
    )
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.addHandler(sh)
    try:
        fh = logging.FileHandler(cfg.log_file, encoding="utf-8")
        fh.setFormatter(fmt)
        logger.addHandler(fh)
    except OSError:
        pass
    return logger
