"""Orchestration: import -> categorize -> benchmark -> score -> persist."""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, Optional

from .categorize import classify_all, tally
from .config import Config
from .database import DB
from .models import Channel, ProbeResult, SourceResult, TestStatus
from .parsers.m3u import parse_m3u_text, deduplicate
from .net.safe_fetch import fetch_text
from .redact import sanitize
from .analysis.benchmark import benchmark_channels
from .analysis.scoring import score_source


def _store_import(db: DB, label: str, kind: str, channels) -> dict[str, Any]:
    channels, removed = deduplicate(channels)
    channels = classify_all(channels)
    sid = uuid.uuid4().hex[:12]
    categories = tally(channels, "category")
    languages = tally(channels, "language")
    countries = tally(channels, "country")
    db.add_source(sid, label, kind, len(channels), {
        "duplicates_removed": removed,
        "categories": categories,
        "languages": languages,
        "countries": countries,
    })
    db.add_channels(sid, [c.to_dict() for c in channels])
    return {
        "source_id": sid, "label": label, "channels_total": len(channels),
        "duplicates_removed": removed, "categories": categories,
        "languages": languages, "countries": countries,
    }


def import_playlist(db: DB, label: str, m3u_text: str) -> dict[str, Any]:
    return _store_import(db, label, "m3u", parse_m3u_text(m3u_text))


async def import_playlist_from_url(db: DB, cfg: Config, label: str,
                                   url: str) -> dict[str, Any]:
    """Fetch an authorized playlist URL (SSRF-protected) and import it."""
    text = await asyncio.to_thread(
        fetch_text,
        url,
        max_bytes=8 * 1024 * 1024,
        timeout=cfg.benchmark.timeout_seconds,
        policy=cfg.network,
        user_agent=cfg.benchmark.user_agent,
    )
    result = _store_import(db, label, "m3u_url", parse_m3u_text(text))
    result["imported_from_url"] = True
    return result


def channels_for(db: DB, sid: str) -> list[Channel]:
    rows = db.get_channels(sid)
    return [Channel(**{k: r.get(k) for k in
            ("name", "url", "category", "country", "language", "group_title")})
            for r in rows]


def build_and_store_result(db: DB, cfg: Config, sid: str,
                           probes: list[ProbeResult]) -> dict[str, Any]:
    """Score a set of probes for a source and persist the run."""
    src = db.get_source(sid)
    if not src:
        raise KeyError(f"source {sid} not found")
    meta = json.loads(src["meta_json"]) if src.get("meta_json") else {}
    result = SourceResult(
        source_id=sid, label=src["label"],
        channels_total=src["channels_total"],
        categories=meta.get("categories", {}),
        languages=meta.get("languages", {}),
        countries=meta.get("countries", {}),
    )
    result = score_source(result, probes, cfg.scoring)
    payload = result.to_dict()
    payload["probes"] = [p.to_dict() for p in probes]
    db.add_run(sid, result.status.value, result.score, payload)
    return payload


async def run_benchmark(db: DB, cfg: Config, sid: str,
                        sample_size: Optional[int] = None) -> dict[str, Any]:
    if not db.get_source(sid):
        raise KeyError(f"source {sid} not found")
    channels = channels_for(db, sid)
    probes = await benchmark_channels(channels, cfg.benchmark, sample_size=sample_size,
                                      policy=cfg.network)
    return build_and_store_result(db, cfg, sid, probes)


def dashboard_data(db: DB) -> dict[str, Any]:
    sources = db.list_sources()
    runs = {r["source_id"]: r for r in db.all_latest_runs()}
    results: list[dict[str, Any]] = []
    for s in sources:
        run = runs.get(s["id"])
        if run and run.get("result"):
            res = run["result"]
            res["source_id"] = s["id"]
            results.append(res)
        else:
            results.append(SourceResult(
                source_id=s["id"], label=s["label"],
                channels_total=s["channels_total"],
                status=TestStatus.NOT_TESTED).to_dict())

    ranked = _rank_dicts(results)

    scored = [r for r in ranked if r.get("score") is not None]
    reachable = [r for r in ranked
                 if (r.get("metrics") or {}).get("reachable_ratio")]

    def _best(metric_path, reverse=True):
        cand = [r for r in scored if _dig(r, metric_path) is not None]
        if not cand:
            return None
        return sorted(cand, key=lambda r: _dig(r, metric_path),
                      reverse=reverse)[0]["label"]

    best_overall = scored[0]["label"] if scored else None
    summary = {
        "sources_total": len(sources),
        "sources_scored": len(scored),
        "sources_incomplete": len([r for r in ranked
                                   if r.get("status") == "INCOMPLETE"]),
        "channels_total": sum(s["channels_total"] for s in sources),
        "best_overall": best_overall,
        "fastest_startup": _best(["metrics", "avg_startup_s"], reverse=False),
        "highest_bitrate": _best(["metrics", "avg_bitrate_kbps"], reverse=True),
        "most_stable": _best(["metrics", "avg_playback_errors"], reverse=False),
        "best_sports": _best_by_category(scored, ("Sports", "Football")),
        "best_arabic": _best_by_language(scored, ("Arabic", "Moroccan")),
        "best_movies_series": _best_by_category(scored, ("Movies", "Series")),
    }
    return sanitize({"summary": summary, "sources": ranked})


def _rank_dicts(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    scored = [r for r in results if r.get("score") is not None]
    unscored = [r for r in results if r.get("score") is None]
    scored.sort(key=lambda r: r["score"], reverse=True)
    return scored + unscored


def _dig(d: dict, path: list[str]):
    cur: Any = d
    for k in path:
        if not isinstance(cur, dict):
            return None
        cur = cur.get(k)
    return cur


def _best_by_category(results, cats) -> Optional[str]:
    best, best_score = None, -1.0
    for r in results:
        covered = sum((r.get("categories") or {}).get(c, 0) for c in cats)
        if covered and r.get("score", 0) and r["score"] > best_score:
            best, best_score = r["label"], r["score"]
    return best


def _best_by_language(results, langs) -> Optional[str]:
    best, best_score = None, -1.0
    for r in results:
        covered = sum((r.get("languages") or {}).get(l, 0) for l in langs)
        if covered and r.get("score", 0) and r["score"] > best_score:
            best, best_score = r["label"], r["score"]
    return best
