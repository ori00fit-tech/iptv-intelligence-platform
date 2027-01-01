"""Orchestration: import -> categorize -> benchmark -> score -> persist."""
from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from statistics import mean
from typing import Any, Optional

from . import export
from . import sources
from .categorize import classify_all, tally
from .config import Config
from .database import DB
from .matching import match
from .models import Channel, ProbeResult, SourceResult, TestStatus
from .names import parse
from .parsers.m3u import parse_m3u_text, deduplicate
from .net.safe_fetch import fetch_text
from .net.health import check_url
from .redact import sanitize
from .analysis.availability import Availability, check_availability
from .analysis.intelligence import channel_intelligence, compare_playlists
from .selection import GROUPS, Chosen, Selection, choose, in_group
from .analysis.benchmark import benchmark_channels
from .analysis.alerts import source_alerts
from .analysis.channels import Measured, score_channel, score_test
from .analysis.compare import compare_sources
from .analysis.scoring import score_source
from .analysis.trends import HISTORY_DAYS, by_hour, change, separate_times
from .versions import group, order, pair, verdict


class NeedsConfirmation(Exception):
    """An update would replace most of a source's channels."""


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


async def import_source(db: DB, cfg: Config, label: str, kind: str, ref: str,
                        **update) -> dict[str, Any]:
    """Import from any authorized source kind through its adapter. The adapter
    produces channels; `_store_import` (dedup, classify, persist) is unchanged."""
    channels = await sources.require(kind).load(ref, cfg)
    return _store_import(db, label, kind, channels, **update)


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


async def portal_health(cfg: Config, url: str) -> dict[str, Any]:
    """Read-only reachability check of one authorized URL (DNS/TLS/status/
    latency). Uses the same SSRF policy as playlist fetching. The result is
    already masked (redacted URL, host only); nothing is stored here."""
    result = await asyncio.to_thread(
        check_url,
        url.strip(),
        policy=cfg.network,
        timeout=cfg.online.timeout_seconds,
        max_redirects=cfg.online.max_redirects,
    )
    return result.to_dict()


def _clean_urls(urls: list[str]) -> list[str]:
    """Trim, drop blanks, and de-duplicate while keeping order."""
    seen, out = set(), []
    for u in urls:
        u = (u or "").strip()
        if u and u not in seen:
            seen.add(u)
            out.append(u)
    return out


async def portal_health_batch(cfg: Config, urls: list[str]) -> dict[str, Any]:
    """Check several authorized URLs with a low, bounded concurrency. The batch
    is capped (no mass scanning) and every result is masked. Raises ValueError
    if the batch is empty or over the cap."""
    cleaned = _clean_urls(urls)
    if not cleaned:
        raise ValueError("No URLs provided.")
    if len(cleaned) > cfg.online.max_urls:
        raise ValueError(f"Too many URLs: {len(cleaned)} (limit {cfg.online.max_urls}).")

    sem = asyncio.Semaphore(cfg.online.max_concurrency)

    async def one(u: str) -> dict[str, Any]:
        async with sem:
            return await portal_health(cfg, u)

    results = await asyncio.gather(*(one(u) for u in cleaned))
    counts: dict[str, int] = {}
    for r in results:
        counts[r["classification"]] = counts.get(r["classification"], 0) + 1
    return {"total": len(results), "counts": counts, "results": results}


_STORED = ("id", "name", "url", "category", "country", "language", "group_title",
           "logo", "tvg_id")


async def availability_run(db: DB, cfg: Config, sid: str, *,
                           channel_ids: Optional[list[int]] = None,
                           control: Optional[Any] = None,
                           emit: Optional[Any] = None) -> dict[str, Any]:
    """Test the availability of a source's channels with a low, bounded
    concurrency and a hard cap — never continuous, never a scanner. Each URL is
    classified by the availability engine (SSRF-safe, masked). `control` (a
    JobControl) allows cancellation between items; `emit` reports progress.
    Results are ephemeral: nothing is stored here."""
    if not db.get_source(sid):
        raise KeyError(f"source {sid} not found")
    ct = cfg.channel_test
    chans = [c for c in channels_for(db, sid, urls=True) if c.url]
    if channel_ids is not None:
        idset = set(channel_ids)
        chans = [c for c in chans if c.id in idset]
    capped = chans[:ct.max_urls]
    total = len(capped)
    counts: dict[str, int] = {s.value: 0 for s in Availability}
    results: list[dict[str, Any]] = []
    queue = list(capped)
    lock = asyncio.Lock()
    done = 0

    async def worker() -> None:
        nonlocal done
        while True:
            if control is not None and control.cancelled:
                return
            async with lock:
                if not queue:
                    return
                ch = queue.pop(0)
            r = await check_availability(
                ch.url, policy=cfg.network,
                http_timeout=ct.http_timeout_seconds,
                probe_timeout=ct.probe_timeout_seconds,
                verify_media=ct.verify_media, max_redirects=ct.max_redirects,
                retries=ct.retry_limit)
            d = r.to_dict()
            d["channel_id"], d["name"] = ch.id, ch.name
            async with lock:
                done += 1
                counts[d["status"]] = counts.get(d["status"], 0) + 1
                results.append(d)
                at = done
            if emit is not None:
                await emit({"type": "tested", "done": at, "total": total,
                            "status": d["status"], "name": ch.name,
                            "channel_id": ch.id})

    workers = [asyncio.create_task(worker())
               for _ in range(max(1, min(ct.max_concurrency, total)))]
    try:
        await asyncio.gather(*workers)
    finally:
        for w in workers:
            w.cancel()
        await asyncio.gather(*workers, return_exceptions=True)
    cancelled = control is not None and control.cancelled
    return {"source_id": sid, "total": total, "tested": len(results),
            "counts": counts, "cancelled": cancelled,
            "results": results, "tested_at": time.time()}


def _channel_dicts(db: DB, sid: str) -> list[dict[str, Any]]:
    """The source's current channels as plain dicts (no URLs), for intelligence."""
    return [{k: getattr(c, k) for k in ("id", "name", "category", "country",
                                        "language", "tvg_id", "logo", "group_title")}
            for c in channels_for(db, sid, urls=False)]


def channel_intelligence_for(db: DB, sid: str) -> dict[str, Any]:
    """Static, network-free Channel Intelligence for one source."""
    src = db.get_source(sid)
    if not src:
        raise KeyError(f"source {sid} not found")
    out = channel_intelligence(_channel_dicts(db, sid))
    out["source"] = {"id": sid, "label": src.get("label"), "kind": src.get("kind"),
                     "imported_at": src.get("created_at")}
    return out


def compare_playlists_for(db: DB, sid_a: str, sid_b: str, *,
                          avail_a: Optional[dict[int, str]] = None,
                          avail_b: Optional[dict[int, str]] = None) -> dict[str, Any]:
    """Compare two imported playlists (new / removed / changed / duplicates, and
    availability changes when availability maps are supplied)."""
    sa, sb = db.get_source(sid_a), db.get_source(sid_b)
    if not sa:
        raise KeyError(f"source {sid_a} not found")
    if not sb:
        raise KeyError(f"source {sid_b} not found")
    return compare_playlists(
        _channel_dicts(db, sid_a), _channel_dicts(db, sid_b),
        label_a=sa.get("label") or sid_a, label_b=sb.get("label") or sid_b,
        avail_a=avail_a, avail_b=avail_b)


def channels_for(db: DB, sid: str, include_removed: bool = False,
                 urls: bool = True) -> list[Channel]:
    return [Channel(**{"url": "", **{k: r[k] for k in _STORED if k in r}})
            for r in db.get_channels(sid, include_removed, urls)]


def chosen_for(db: DB, sid: str, selection: Optional[Selection] = None) -> Chosen:
    """The channels a selection means, right now. Fails if there are none."""
    chosen = choose(channels_for(db, sid), selection or Selection(),
                    db.favorite_ids(sid), db.tried_ids(sid))
    if not chosen.channels:
        raise ValueError("No channel matches this choice.")
    return chosen


def build_and_store_result(db: DB, cfg: Config, sid: str, probes: list[ProbeResult],
                           chosen: Optional[Chosen] = None) -> dict[str, Any]:
    """Score a set of probes and persist the run. `chosen` is what the tested
    channels were drawn from; without it, the whole playlist."""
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
    about = chosen.about if chosen else None
    result = score_source(result, probes, cfg.scoring, breadth=about is None)
    if about is not None:
        result.notes.append(f"Only these channels: {about}. The source's own score is not affected.")
    channels = {c.id: c for c in channels_for(db, sid, include_removed=True, urls=False)}
    judged = []
    for group in chosen.groups if chosen else GROUPS:
        field, values = GROUPS[group]
        totals = result.categories if field == "category" else result.languages
        total = sum(totals.get(v, 0) for v in values)
        if not total:
            continue
        part = [p for p in probes if p.channel_id in channels and in_group(channels[p.channel_id], group)]
        g = score_source(SourceResult(source_id=sid, label="", channels_total=total),
                         part, cfg.scoring, breadth=False)
        result.groups[group] = {"score": g.score, "tested": g.channels_tested,
                                "ok": g.channels_ok, "total": total}
        # A sample that happened to hold one sports channel must not replace an
        # earlier real test of sports; one where enough channels failed must.
        if g.channels_tested >= min(cfg.scoring.min_channels, total):
            judged.append(group)
    payload = result.to_dict()
    payload["probes"] = [p.to_dict() for p in probes]
    db.add_run(sid, result.status.value, result.score, payload, about=about, groups=tuple(judged))
    return payload


async def run_benchmark(db: DB, cfg: Config, sid: str, sample_size: Optional[int] = None,
                        selection: Optional[Selection] = None) -> dict[str, Any]:
    if not db.get_source(sid):
        raise KeyError(f"source {sid} not found")
    chosen = chosen_for(db, sid, selection)
    probes = await benchmark_channels(chosen.channels, cfg.benchmark, sample_size=sample_size,
                                      policy=cfg.network)
    return build_and_store_result(db, cfg, sid, probes, chosen)


def channel_scores(db: DB, cfg: Config, sid: str) -> dict[int, dict[str, Any]]:
    """The score of every channel tested so far, computed from the stored tests."""
    now = time.time()
    last = db.last_tested(sid)
    tests: dict[int, list[tuple[float, Measured]]] = {cid: [] for cid in last}
    since = now - cfg.scoring.channel.window_days * 86400
    for at, cid, p in db.channel_tests(sid, since):
        if cid in tests:                  # else stored since the line above
            tests[cid].append((at, Measured.of(p)))
    scores = {cid: score_channel(t, cfg.scoring, now, last[cid]) for cid, t in tests.items()}
    for cid, s in scores.items():
        if not s["tests"] and last[cid] >= since:
            s["why"] = "Not tested: this app refused the address. See History for the reason."
    return scores


def compare_sources_across(db: DB, cfg: Config) -> dict[str, Any]:
    """Which source serves each shared channel best, from stored scores.

    Reads every non-archived source's channels and their channel scores and
    compares the same channel across sources. Names only: no address, so no
    credential, ever reaches the comparison."""
    data = []
    for src in db.list_sources():
        sid = src["id"]
        scores = channel_scores(db, cfg, sid)
        channels = []
        for c in channels_for(db, sid, urls=False):
            s = scores.get(c.id)
            channels.append({"name": c.name, "category": c.category,
                             "score": s["score"] if s else None,
                             "confidence": s["confidence"] if s else None})
        data.append({"source_id": sid, "label": src["label"], "channels": channels})
    return compare_sources(data)


def history_summary(db: DB, cfg: Config, sid: str) -> dict[str, Any]:
    """A read-only digest of one source's run history: how reliably it produced
    a score, its best/worst/latest score, and whether quality is trending."""
    now = time.time()
    runs = db.list_runs(sid, limit=1000)
    full = [r for r in runs if not r.get("about") and r.get("trust") == "TRUSTED"]
    scored = [r for r in full if r.get("score") is not None]
    scores = [float(r["score"]) for r in scored]
    series = [(r["created_at"], float(r["score"])) for r in scored]
    times = [r["created_at"] for r in full]
    drift = change(series, now, 5.0)
    return {
        "source_id": sid,
        "runs": len(full),
        "scored_runs": len(scored),
        "availability": round(len(scored) / len(full), 3) if full else None,
        "span_days": round((max(times) - min(times)) / 86400, 1) if len(times) >= 2 else 0.0,
        "last_run_at": max(times) if times else None,
        "last_status": full[0].get("status") if full else None,
        "score": {
            "latest": scores[0] if scores else None,     # list_runs is newest-first
            "best": max(scores) if scores else None,
            "worst": min(scores) if scores else None,
            "average": round(mean(scores), 1) if scores else None,
        },
        "trend": drift,                                   # None if too little history
    }


def quality_alerts(db: DB, cfg: Config) -> dict[str, Any]:
    """Sources whose quality or availability has dropped, from run history."""
    now = time.time()
    out = []
    for src in db.list_sources():
        found = source_alerts(db.list_runs(src["id"], limit=500), now)
        if found:
            out.append({"source_id": src["id"], "label": src["label"], "alerts": found})
    return {"sources": out, "count": sum(len(s["alerts"]) for s in out)}


def list_channels(db: DB, cfg: Config, sid: str, selection: Selection, limit: Optional[int] = None,
                  offset: int = 0, best_first: bool = False) -> dict[str, Any]:
    """The channels a selection means, and the choices this source offers."""
    channels, favorites = channels_for(db, sid, urls=False), db.favorite_ids(sid)
    scores = channel_scores(db, cfg, sid)
    untested = score_channel([], cfg.scoring, 0)
    picked = choose(channels, selection, favorites, set(scores)).channels
    if best_first:                        # unscored ones last, in playlist order
        picked.sort(key=lambda c: 1 if (q := scores.get(c.id, untested)["score"]) is None else -q)
    page = picked[offset:] if limit is None else picked[offset:offset + limit]
    return {
        "total": len(picked),
        "channels": [{**{k: getattr(c, k) for k in _STORED if k != "url"},
                      "favorite": c.id in favorites, "tried": c.id in scores,
                      "quality": scores.get(c.id, untested)} for c in page],
        "choices": {
            "all": len(channels),
            "favorites": sum(c.id in favorites for c in channels),
            "groups": {g: n for g in GROUPS if (n := sum(in_group(c, g) for c in channels))},
            "categories": tally(channels, "category"),
        },
    }


# The smallest changes worth reporting: points, and seconds with a share.
_POINTS, _SECONDS, _SHARE = 10.0, 0.5, 0.25


def trend(db: DB, cfg: Config, sid: str, channel_id: Optional[int] = None) -> dict[str, Any]:
    """How one channel, or a whole source, developed. For a source each test is
    compared with the same channel's own average, so that testing other
    channels than before does not look like a change."""
    now = time.time()
    scores: dict[int, list[tuple[float, float]]] = defaultdict(list)
    starts: dict[int, list[tuple[float, float]]] = defaultdict(list)
    tests = []
    for at, cid, p in db.channel_tests(sid, now - HISTORY_DAYS * 86400, channel_id):
        m = Measured.of(p)
        score = score_test(m, cfg.scoring)
        if score is not None:
            scores[cid].append((at, score))
        if m.time_to_first_frame_s is not None:
            starts[cid].append((at, m.time_to_first_frame_s))
        if channel_id is not None:
            tests.append({"at": at, "score": None if score is None else round(score, 1),
                          **m._asdict(), "error": p.get("error")})

    def together(series: dict[int, list[tuple[float, float]]]) -> list[tuple[float, float]]:
        repeated = [s for s in series.values() if len(separate_times(s)) >= 2]
        if channel_id is not None or not repeated:
            return [x for s in series.values() for x in s]
        level = mean(v for s in repeated for _, v in s)
        return [(t, v - mean(x for _, x in s) + level) for s in repeated for t, v in s]
    overall = together(scores)
    return {
        "quality": change(overall, now, _POINTS),
        "startup": change(together(starts), now, _SECONDS, _SHARE),
        "hours": by_hour(overall, now, _POINTS),
        "tests": sorted(tests, key=lambda t: -t["at"])[:50],
        "tests_total": len(tests) if channel_id is not None else sum(map(len, scores.values())),
    }


@dataclass
class _Names:
    """The current channels of all sources, by what their names say. A member
    is (source id, channel id, name, marks)."""
    items: list = field(default_factory=list)             # as versions.group() takes them
    taken_out: dict = field(default_factory=lambda: defaultdict(list))
    unnamed: list = field(default_factory=list)
    favorites: set[int] = field(default_factory=set)
    labels: dict[str, str] = field(default_factory=dict)


def _read_names(db: DB) -> _Names:
    out, apart = _Names(), db.separate_ids()
    for s in db.list_sources():
        out.labels[s["id"]] = s["label"]
        out.favorites |= db.favorite_ids(s["id"])
        for cid, name, title in db.channel_names(s["id"]):
            named = parse(name, title)
            member = (s["id"], cid, name, named.marks)
            if named.identity is None:
                out.unnamed.append(member)
            elif cid in apart:
                out.taken_out[named.identity].append(member)
            else:
                out.items.append((member, named.identity, named.loose))
    return out


def best_channels(db: DB, cfg: Config, favorites_only: bool = False,
                  min_score: float = 50) -> dict[str, list[int]]:
    """Source id -> channel ids: the best version of every channel that scored
    at least `min_score`. Channels without a score are left out."""
    names = _read_names(db)
    groups = [g.members for g in group(names.items, db.name_decisions())]
    groups += [[m] for m in names.unnamed] + [[m] for ms in names.taken_out.values() for m in ms]
    scores = {sid: channel_scores(db, cfg, sid) for sid in names.labels}
    out: dict[str, list[int]] = defaultdict(list)
    for members in groups:
        if favorites_only and not any(m[1] in names.favorites for m in members):
            continue
        scored = [{"at": m, "quality": q} for m in members
                  if (q := scores[m[0]].get(m[1])) and q["score"] is not None]
        if scored:
            best = order(scored)[0]
            if best["quality"]["score"] >= max(min_score, 0.1):       # 0: never played
                out[best["at"][0]].append(best["at"][1])
    return dict(out)


def best_playlist(db: DB, cfg: Config, favorites_only: bool = False,
                  min_score: float = 50) -> str:
    """An M3U of the best channels. It contains the real addresses, and with
    them the subscription's credentials, or a player could not use it."""
    chosen = best_channels(db, cfg, favorites_only, min_score)
    channels = [c for sid, ids in chosen.items() for c in db.channels_by_id(sid, ids).values()]
    channels.sort(key=lambda c: ((c["category"] or "").casefold(), (c["name"] or "").casefold()))
    return export.to_m3u(channels)


def list_versions(db: DB, cfg: Config, search: str = "", show: str = "all",
                  limit: int = 25, offset: int = 0) -> dict[str, Any]:
    """Channels that exist in several versions, over all sources, best first.
    `show`: all, favorites, or similar (names the user has not judged yet)."""
    names, decisions = _read_names(db), db.name_decisions()
    taken_out, favorites, labels = names.taken_out, names.favorites, names.labels
    words = search.casefold().split()
    found = []
    for g in group(names.items, decisions):
        if len(g.members) + sum(len(taken_out[i]) for i in g.identities) < 2 and not g.similar:
            continue
        if show == "similar" and not g.similar:
            continue
        if show == "favorites" and not any(m[1] in favorites for m in g.members):
            continue
        if words and not any(all(w in m[2].casefold() for w in words) for m in g.members):
            continue
        found.append(g)
    # Those that can be compared between sources first, then by name.
    found.sort(key=lambda g: (-len({m[0] for m in g.members}), g.identities[0].words))
    page = found[offset:offset + limit]
    scores = {sid: channel_scores(db, cfg, sid)
              for sid in {m[0] for g in page for m in g.members}}
    untested = score_channel([], cfg.scoring, 0)

    def brief(member) -> dict[str, Any]:
        sid, cid, name, marks = member
        return {"source_id": sid, "source": labels[sid], "id": cid, "name": name,
                "marks": list(marks)}
    out = []
    for g in page:
        versions = order([{**brief(m), "favorite": m[1] in favorites,
                           "quality": scores[m[0]].get(m[1], untested)} for m in g.members])
        texts = {str(i) for i in g.identities}
        out.append({
            "name": min((m[2] for m in g.members), key=len),
            "versions": versions, "verdict": verdict(versions, cfg.scoring.channel.weights),
            "similar": [{"pair": pair(g.identities[0], o.identities[0]),
                         "names": [brief(m) for m in o.members[:3]], "count": len(o.members)}
                        for o in g.similar],
            "taken_out": [brief(m) for i in g.identities for m in taken_out[i]],
            "answers": [{"pair": p, "same": same} for p, same in decisions.items()
                        if (texts >= set(p) if same else texts & set(p))],
        })
    return {"total": len(found), "groups": out}


def dashboard_data(db: DB) -> dict[str, Any]:
    sources = db.list_sources()
    results: list[dict[str, Any]] = []
    for s in sources:
        run = db.latest_run(s["id"], trusted=True)
        if run:
            res = run["result"]
            res["source_id"] = s["id"]
            res["channels_total"] = s["channels_total"]      # the playlist may be newer
        else:
            res = _untrusted_result(s, db.latest_run(s["id"], trusted=False))
            if not res["legacy"] and db.count_runs(s["id"]):
                res["notes"].append("Only chosen channels were tested so far. "
                                    "Press Test to score the whole source.")
        res["groups"] = dict(res.get("groups") or {})
        for group in GROUPS:
            if newest := db.latest_group_run(s["id"], group):
                res["groups"][group] = {**newest["result"]["groups"][group],
                                        "created_at": newest["created_at"]}
        results.append(res)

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
