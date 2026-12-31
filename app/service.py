"""Orchestration: import -> categorize -> benchmark -> score -> persist."""
from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any, Optional

from .categorize import classify_all, tally
from .config import Config
from .database import DB
from .matching import match
from .models import Channel, ProbeResult, SourceResult, TestStatus
from .parsers.m3u import parse_m3u_text, deduplicate
from .net.safe_fetch import fetch_text
from .redact import sanitize
from .analysis.benchmark import benchmark_channels
from .analysis.scoring import score_source


class NeedsConfirmation(Exception):
    """An update would replace most of a source's channels."""


# Kinds of channels that are scored on their own: channel field, values.
GROUPS = {
    "sports": ("category", ("Sports", "Football")),
    "movies_series": ("category", ("Movies", "Series")),
    "arabic": ("language", ("Arabic", "Moroccan")),
}


def _store_import(db: DB, label: str, kind: str, channels, *,
                  update: Optional[str] = None, confirmed: bool = False) -> dict[str, Any]:
    """Add a source or, with `update`, give an existing one a new playlist."""
    channels, removed = deduplicate(channels)
    channels = classify_all(channels)
    meta = {
        "duplicates_removed": removed,
        "categories": tally(channels, "category"),
        "languages": tally(channels, "language"),
        "countries": tally(channels, "country"),
    }
    rows = [c.to_dict() for c in channels]
    if update is None:
        sid = uuid.uuid4().hex[:12]
        db.add_source(sid, label, kind, len(channels), meta)
        db.add_channels(sid, rows)
        return {"source_id": sid, "label": label, "channels_total": len(channels), **meta}

    src = db.get_source(update)
    if not src:
        raise KeyError(f"source {update} not found")
    if not rows:
        raise ValueError("This playlist has no channels, so nothing was changed.")
    old = db.get_channels(update, include_removed=True)
    ids = match(old, rows)
    current = {c["id"] for c in old if not c["removed"]}
    kept = len(current & set(ids))
    if not confirmed and kept < len(current) / 2:
        raise NeedsConfirmation(
            f"Only {kept} of the {len(current)} channels in this source are in the new "
            "playlist. It may belong to another source.")
    changes = db.update_channels(update, old, rows, ids, meta)
    return {"source_id": update, "label": src["label"], "updated": changes,
            "channels_total": len(channels), **meta}


def import_playlist(db: DB, label: str, m3u_text: str, *, kind: str = "m3u",
                    **update) -> dict[str, Any]:
    return _store_import(db, label, kind, parse_m3u_text(m3u_text), **update)


async def fetch_playlist(cfg: Config, url: str) -> str:
    """Fetch an authorized playlist URL (SSRF-protected)."""
    return await asyncio.to_thread(
        fetch_text,
        url,
        max_bytes=8 * 1024 * 1024,
        timeout=cfg.benchmark.timeout_seconds,
        policy=cfg.network,
        user_agent=cfg.benchmark.user_agent,
    )


def channels_for(db: DB, sid: str) -> list[Channel]:
    rows = db.get_channels(sid)
    return [Channel(**{k: r.get(k) for k in
            ("id", "name", "url", "category", "country", "language", "group_title")})
            for r in rows]


def build_and_store_result(db: DB, cfg: Config, sid: str,
                           probes: list[ProbeResult]) -> dict[str, Any]:
    """Score a set of probes for a source and persist the run."""
    src = db.get_source(sid, include_archived=True)   # archived while running: keep it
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
    channels = {c["id"]: c for c in db.get_channels(sid, include_removed=True)}
    for group, (attr, values) in GROUPS.items():
        total = sum(getattr(result, {"category": "categories", "language": "languages"}[attr])
                    .get(v, 0) for v in values)
        if total:
            part = [p for p in probes if channels.get(p.channel_id, {}).get(attr) in values]
            g = score_source(SourceResult(source_id=sid, label="", channels_total=total),
                             part, cfg.scoring, breadth=False)
            result.groups[group] = {"score": g.score, "tested": g.channels_tested,
                                    "ok": g.channels_ok, "total": total}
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
    results: list[dict[str, Any]] = []
    for s in sources:
        run = db.latest_run(s["id"], trusted=True)
        if run:
            res = run["result"]
            res["source_id"] = s["id"]
            res["channels_total"] = s["channels_total"]      # the playlist may be newer
            results.append(res)
        else:
            results.append(_untrusted_result(s, db.latest_run(s["id"], trusted=False)))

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
        "sources_legacy": len([r for r in ranked if r.get("legacy")]),
        "channels_total": sum(s["channels_total"] for s in sources),
        "best_overall": best_overall,
        "fastest_startup": _best(["metrics", "avg_startup_s"], reverse=False),
        "highest_bitrate": _best(["metrics", "avg_bitrate_kbps"], reverse=True),
        "most_stable": _best(["subscores", "stability"], reverse=True),
        "best_sports": _best_in_group(ranked, "sports"),
        "best_arabic": _best_in_group(ranked, "arabic"),
        "best_movies_series": _best_in_group(ranked, "movies_series"),
    }
    return sanitize({"summary": summary, "sources": ranked})


def _untrusted_result(src: dict[str, Any], old: Optional[dict[str, Any]]) -> dict[str, Any]:
    """A source without a trusted result. Old numbers are shown apart, exactly
    as stored, and never feed the score, the ranking or the 'best' cards."""
    res = SourceResult(source_id=src["id"], label=src["label"],
                       channels_total=src["channels_total"])
    if old:
        res.status = TestStatus.LEGACY_UNTRUSTED
        res.method = 0
        res.legacy = {"trust": TestStatus.LEGACY_UNTRUSTED.value,
                      "created_at": old["created_at"], "status": old["status"],
                      "score": old["score"], "metrics": old["result"].get("metrics") or {}}
        res.notes.append("Only v0.2.0 results exist. Their method was unreliable, "
                         "so they are not ranked. Test again.")
    return res.to_dict()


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


def _best_in_group(results: list[dict[str, Any]], group: str) -> Optional[str]:
    """The source whose *tested* channels of this kind scored best. Results
    older than v0.3 did not score kinds separately, so they make no claim."""
    scored = [(score, r["label"]) for r in results
              if (score := _dig(r, ["groups", group, "score"])) is not None]
    return max(scored, key=lambda x: x[0])[1] if scored else None
