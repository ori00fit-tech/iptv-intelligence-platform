"""FastAPI application — REST API + dashboard for IPTV Intelligence."""
from __future__ import annotations

import asyncio
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal, Optional

from fastapi import Body, FastAPI, File, Form, HTTPException, Query, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import Field

from . import __version__, backup, export
from .auth import COOKIE_NAME, AuthManager, LockedOut
from .config import load_config, setup_logging
from .analysis.probe import FFMPEG_MISSING, ffmpeg_missing
from .crypto import Cipher, VaultError, create_key, is_sensitive, load_key
from .database import DB, restorable_content
from .jobs import JobManager, TooManyJobs
from .avjobs import AvailabilityJobManager, TooManyJobs as TooManyAvJobs
from .monitor import monitor_loop, status as monitor_status
from .net.policy import FetchError, SSRFError
from .parsers.inventory import parse_inventory
from .redact import install_log_redaction, sanitize
from .security import SecurityMiddleware, session_token
from .selection import Selection
from .service import (NeedsConfirmation, availability_run, best_channels, best_playlist,
                      channel_intelligence_for, compare_playlists_for, compare_sources_across,
                      dashboard_data, history_summary, import_playlist, import_source,
                      list_channels, list_versions, portal_health, portal_health_batch,
                      quality_alerts, run_benchmark, trend)
from .analysis.availability import ffprobe_available

_STATIC = Path(__file__).resolve().parent / "static"

cfg = load_config()
logger = setup_logging(cfg)


def open_vault() -> Cipher:
    path = cfg.security.key_file
    if path.exists():
        return load_key(path)
    if DB.needs_existing_key(cfg.db_path):
        raise VaultError(
            f"The encryption key {path} is missing, so the saved data cannot be read. "
            f"Put the key file back. If it is lost, move {cfg.db_path} away and restore "
            "a passphrase backup.")
    print(f"Creating encryption key: {path}", flush=True)
    return create_key(path)


db = DB(cfg.db_path, open_vault())
jobs = JobManager(db, cfg)
avjobs = AvailabilityJobManager(db, cfg)


def announce_pin(pin: str) -> None:
    # Console only: the PIN must never go through the logger into the log file.
    print(f"\n  Pairing PIN (one device, single use): {pin[:4]} {pin[4:]}\n", flush=True)


auth = AuthManager(db.connection, session_days=cfg.security.session_days,
                   idle_days=cfg.security.idle_days, announce=announce_pin)


@asynccontextmanager
async def lifespan(_: FastAPI):
    install_log_redaction("uvicorn", "uvicorn.access", "uvicorn.error")
    announce_pin(auth.current_pin)
    stop = asyncio.Event()
    task = (asyncio.create_task(monitor_loop(db, cfg, jobs, stop))
            if cfg.monitor.enabled else None)
    try:
        yield
    finally:
        if task is not None:
            stop.set()
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass


# Interactive docs are off: they load scripts from a public CDN.
app = FastAPI(title="IPTV Intelligence", version=__version__, lifespan=lifespan,
              docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SecurityMiddleware, auth=auth,
                   allowed_hosts=cfg.security.allowed_hosts,
                   max_body_bytes=cfg.security.max_upload_bytes)


@app.exception_handler(RequestValidationError)
async def invalid_request(_: Request, exc: RequestValidationError) -> JSONResponse:
    """The default handler echoes submitted values, which may hold credentials."""
    fields = sorted({str(e["loc"][-1]) for e in exc.errors() if e.get("loc")})
    return JSONResponse({"detail": "Invalid or missing field: " + ", ".join(fields)}, 422)


@app.get("/login", response_class=HTMLResponse)
async def login_page() -> HTMLResponse:
    return HTMLResponse((_STATIC / "login.html").read_text(encoding="utf-8"))


@app.post("/api/auth/login")
async def api_login(request: Request, pin: str = Body(..., max_length=32),
                    device_name: str = Body("", max_length=60)) -> JSONResponse:
    ip = request.client.host if request.client else "unknown"
    try:
        token = auth.pair(pin.replace(" ", ""), device_name, ip)
    except LockedOut:
        raise HTTPException(429, "Too many wrong PINs. Try again in 15 minutes.")
    if not token:
        logger.warning("failed pairing attempt from %s", ip)
        raise HTTPException(401, "Wrong PIN. Use the latest one shown on the computer.")
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE_NAME, token, max_age=int(cfg.security.session_days * 86400),
                    httponly=True, samesite="strict", path="/",
                    secure=request.url.scheme == "https")
    return resp


@app.post("/api/auth/logout")
async def api_logout(request: Request) -> JSONResponse:
    device = auth.device_for(session_token(request.headers))
    if device:
        auth.revoke(device)
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE_NAME, path="/")
    return resp


@app.get("/api/auth/devices")
async def api_devices(request: Request) -> dict:
    return {"devices": auth.list_devices(),
            "current": auth.device_for(session_token(request.headers))}


@app.delete("/api/auth/devices/{device_id}")
async def api_revoke_device(device_id: str) -> dict:
    if not auth.revoke(device_id):
        raise HTTPException(404, "device not found")
    return {"revoked": device_id}


@app.get("/", response_class=HTMLResponse)
async def index() -> HTMLResponse:
    return HTMLResponse((_STATIC / "index.html").read_text(encoding="utf-8"))


@app.get("/api/health")
async def health() -> dict:
    return {"status": "ok", "version": __version__}


@app.get("/api/config")
async def get_config() -> dict:
    return {
        "benchmark": {
            "sample_seconds": cfg.benchmark.sample_seconds,
            "timeout_seconds": cfg.benchmark.timeout_seconds,
            "max_concurrency": cfg.benchmark.max_concurrency,
        },
        "weights": cfg.scoring.weights,
    }


@app.get("/api/dashboard")
async def api_dashboard() -> dict:
    job = jobs.active()
    return {**dashboard_data(db), "version": __version__,
            "active_job": job.snapshot() if job else None,
            "problems": [FFMPEG_MISSING] if ffmpeg_missing() else []}


@app.get("/api/sources")
async def api_sources() -> dict:
    return sanitize({"sources": db.list_sources()})


@app.get("/api/compare")
async def api_compare() -> dict:
    """Which source serves each shared channel best (names only, no addresses)."""
    return sanitize(await asyncio.to_thread(compare_sources_across, db, cfg))


@app.get("/api/alerts")
async def api_alerts() -> dict:
    """Sources whose quality or availability has dropped, from run history."""
    return sanitize(await asyncio.to_thread(quality_alerts, db, cfg))


@app.get("/api/monitor")
async def api_monitor() -> dict:
    """Periodic-monitoring settings and what a pass would test right now."""
    return sanitize(monitor_status(db, cfg, jobs))


def _require_online() -> None:
    """Online features stay off until explicitly enabled in config.yaml."""
    if not cfg.online.enabled:
        raise HTTPException(503, "Online features are disabled. Set online.enabled: "
                                 "true in config.yaml to turn on the portal health check.")


def _require_channel_test() -> None:
    """Channel availability testing stays off until explicitly enabled."""
    if not cfg.channel_test.enabled:
        raise HTTPException(503, "Channel availability testing is disabled. Set "
                                 "channel_test.enabled: true in config.yaml to turn it on.")


@app.get("/api/online")
async def api_online() -> dict:
    """Whether the online portal health check is enabled, and its limits."""
    return {"enabled": cfg.online.enabled,
            "timeout_seconds": cfg.online.timeout_seconds,
            "max_redirects": cfg.online.max_redirects}


@app.post("/api/portal/health")
async def api_portal_health(url: str = Form(..., max_length=4096)) -> JSONResponse:
    """Read-only reachability check of one authorized URL (DNS/TLS/status/
    latency). Not a portal/Stalker/MAC checker. Result is already masked."""
    _require_online()
    if not url.strip():
        raise HTTPException(400, "No URL provided.")
    result = await portal_health(cfg, url)
    return JSONResponse(sanitize(result))


@app.post("/api/portal/health/batch")
async def api_portal_health_batch(urls: str = Form(..., max_length=100_000)) -> JSONResponse:
    """Read-only reachability check of several authorized URLs (one per line),
    with a low, bounded concurrency and a cap. Results are masked."""
    _require_online()
    try:
        result = await portal_health_batch(cfg, urls.splitlines())
    except ValueError as e:
        raise HTTPException(400, str(e))
    return JSONResponse(sanitize(result))


@app.get("/api/channel-test")
async def api_channel_test() -> dict:
    """Whether channel availability testing is enabled, its limits, and whether
    ffprobe (for media verification) is present."""
    ct = cfg.channel_test
    return {"enabled": ct.enabled, "max_concurrency": ct.max_concurrency,
            "max_urls": ct.max_urls, "retry_limit": ct.retry_limit,
            "verify_media": ct.verify_media, "ffprobe": ffprobe_available()}


@app.post("/api/sources/{sid}/availability")
async def api_availability(sid: str,
                           channel_ids: Optional[list[int]] = Body(None)) -> dict:
    """Start a controlled availability run over a source's channels; stream
    progress via SSE. Gated, bounded, never continuous."""
    _require_channel_test()
    try:
        job = avjobs.start(sid, channel_ids)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except TooManyAvJobs as e:
        raise HTTPException(429, str(e))
    return job.snapshot()


@app.post("/api/sources/{sid}/availability/sync")
async def api_availability_sync(sid: str,
                                channel_ids: Optional[list[int]] = Body(None)) -> dict:
    """Blocking availability run (no live progress) — handy for scripts/tests."""
    _require_channel_test()
    try:
        return sanitize(await availability_run(db, cfg, sid, channel_ids=channel_ids))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/avjobs/{job_id}")
async def api_avjob(job_id: str) -> dict:
    job = avjobs.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    snap = job.snapshot()
    snap["result"] = sanitize(job.result)
    return snap


@app.get("/api/avjobs/{job_id}/events")
async def api_avjob_events(job_id: str, request: Request) -> StreamingResponse:
    job = avjobs.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    token = session_token(request.headers)
    return StreamingResponse(
        avjobs.subscribe(job, authorized=lambda: auth.device_for(token) is not None),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/avjobs/{job_id}/cancel")
async def api_avjob_cancel(job_id: str) -> dict:
    if not avjobs.cancel(job_id):
        raise HTTPException(409, "cannot cancel job in its current state")
    return {"job_id": job_id, "action": "cancel", "ok": True}


@app.get("/api/sources/{sid}/intelligence")
async def api_intelligence(sid: str) -> dict:
    """Static, network-free Channel Intelligence for one source."""
    try:
        return sanitize(channel_intelligence_for(db, sid))
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.post("/api/compare/playlists")
async def api_compare_playlists(
    a: str = Body(..., max_length=64), b: str = Body(..., max_length=64),
    avail_a: Optional[dict[int, str]] = Body(None),
    avail_b: Optional[dict[int, str]] = Body(None)) -> dict:
    """Compare two imported playlists (new / removed / changed / duplicates, and
    availability changes when availability maps are supplied). Network-free."""
    try:
        return sanitize(compare_playlists_for(db, a, b, avail_a=avail_a, avail_b=avail_b))
    except KeyError as e:
        raise HTTPException(404, str(e))


def _update_args(source_id: str, confirm: bool) -> dict:
    """Arguments for giving an existing source a new playlist; {} for a new source."""
    if not source_id:
        return {}
    if not db.get_source(source_id):
        raise HTTPException(404, "source not found")
    if jobs.busy():
        raise HTTPException(409, "A benchmark is running. Wait for it or cancel it.")
    return {"update": source_id, "confirmed": confirm}


def _needs_confirmation(e: NeedsConfirmation) -> JSONResponse:
    return JSONResponse({"detail": str(e), "needs_confirmation": True}, 409)


@app.post("/api/sources/import")
async def api_import(
    label: str = Form("", max_length=120),
    playlist_text: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
    source_id: str = Form("", max_length=64),
    confirm: bool = Form(False),
) -> JSONResponse:
    text = playlist_text or ""
    if file is not None:
        text = (await file.read()).decode("utf-8", "replace")
    if not text.strip():
        raise HTTPException(400, "No playlist content provided.")
    try:
        result = import_playlist(db, label.strip() or "Untitled", text,
                                 **_update_args(source_id, confirm))
    except NeedsConfirmation as e:
        return _needs_confirmation(e)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return JSONResponse(sanitize(result))


@app.post("/api/sources/import_url")
async def api_import_url(label: str = Form("", max_length=120),
                         url: str = Form(..., max_length=4096),
                         source_id: str = Form("", max_length=64),
                         confirm: bool = Form(False)) -> JSONResponse:
    _update_args(source_id, confirm)              # refuse before contacting anyone
    try:
        result = await import_source(db, cfg, label.strip() or "Untitled", "m3u_url",
                                     url.strip(), **_update_args(source_id, confirm))
    except SSRFError as e:
        raise HTTPException(400, f"Blocked destination: {e}")
    except FetchError as e:
        raise HTTPException(400, f"Fetch failed: {e}")
    except NeedsConfirmation as e:
        return _needs_confirmation(e)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return JSONResponse(sanitize({**result, "imported_from_url": True}))


@app.post("/api/sources/import_stream")
async def api_import_stream(label: str = Form("", max_length=120),
                            url: str = Form(..., max_length=4096),
                            source_id: str = Form("", max_length=64),
                            confirm: bool = Form(False)) -> JSONResponse:
    """Add one direct stream URL as a source. The address is not contacted here;
    it is tested later through the egress policy proxy like any other channel."""
    stream = url.strip()
    if not stream.lower().startswith(("http://", "https://")):
        raise HTTPException(400, "Only http/https stream URLs can be added.")
    try:
        result = await import_source(db, cfg, label.strip() or "Untitled", "direct",
                                     stream, **_update_args(source_id, confirm))
    except NeedsConfirmation as e:
        return _needs_confirmation(e)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return JSONResponse(sanitize({**result, "direct_stream": True}))


def _require_ffmpeg() -> None:
    """Without FFmpeg every channel would be recorded as dead."""
    if ffmpeg_missing():
        raise HTTPException(503, FFMPEG_MISSING)


@app.post("/api/sources/{sid}/benchmark")
async def api_benchmark(
    sid: str,
    sample_size: Optional[int] = Body(None, ge=1),
    select: Optional[Selection] = Body(None)) -> dict:
    """Start a live benchmark job and return its id (stream via SSE)."""
    _require_ffmpeg()
    try:
        job = jobs.start(sid, sample_size, select)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except TooManyJobs as e:
        raise HTTPException(429, str(e))
    return job.snapshot()


@app.post("/api/sources/{sid}/benchmark/sync")
async def api_benchmark_sync(
    sid: str,
    sample_size: Optional[int] = Body(None, ge=1),
    select: Optional[Selection] = Body(None)) -> dict:
    """Blocking benchmark (no live progress) — handy for scripts/tests."""
    _require_ffmpeg()
    try:
        return sanitize(await run_benchmark(db, cfg, sid, sample_size, select))
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.get("/api/jobs/{job_id}")
async def api_job(job_id: str) -> dict:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    snap = job.snapshot()
    snap["result"] = sanitize(job.result)
    return snap


@app.get("/api/jobs/{job_id}/events")
async def api_job_events(job_id: str, request: Request) -> StreamingResponse:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    token = session_token(request.headers)
    return StreamingResponse(
        jobs.subscribe(job, authorized=lambda: auth.device_for(token) is not None),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@app.post("/api/jobs/{job_id}/{action}")
async def api_job_control(job_id: str, action: str) -> dict:
    if action not in ("pause", "resume", "cancel"):
        raise HTTPException(400, "action must be pause, resume or cancel")
    ok = getattr(jobs, action)(job_id)
    if not ok:
        raise HTTPException(409, f"cannot {action} job in its current state")
    return {"job_id": job_id, "action": action, "ok": True}


@app.get("/api/sources/{sid}/history")
async def api_history(sid: str, limit: int = Query(200, ge=1, le=1000),
                      offset: int = Query(0, ge=0)) -> dict:
    if not db.get_source(sid):
        raise HTTPException(404, "source not found")
    return {"runs": db.list_runs(sid, limit, offset), "total": db.count_runs(sid)}


@app.get("/api/sources/{sid}/summary")
async def api_summary(sid: str) -> dict:
    """A digest of this source's run history: availability, scores, trend."""
    if not db.get_source(sid):
        raise HTTPException(404, "source not found")
    return sanitize(await asyncio.to_thread(history_summary, db, cfg, sid))


_CHANNEL_FIELDS = ("name", "status", "time_to_first_frame_s", "avg_bitrate_kbps", "height",
                   "rebuffer_ratio", "error")


@app.get("/api/sources/{sid}/history/{run_id}")
async def api_run(sid: str, run_id: int) -> dict:
    """One past result, channel by channel."""
    run = db.get_run(sid, run_id) if db.get_source(sid) else None
    if not run:
        raise HTTPException(404, "result not found")
    result = run.pop("result")
    probes = [p for p in result.get("probes") or [] if isinstance(p, dict)]
    return sanitize({**run, "notes": result.get("notes") or [],
                     "channels": [{k: p.get(k) for k in _CHANNEL_FIELDS} for p in probes]})


@app.delete("/api/sources/{sid}")
async def api_delete(sid: str) -> dict:
    """Archive: hides the source and keeps its results. Nothing is deleted."""
    if not db.get_source(sid):
        raise HTTPException(404, "source not found")
    db.archive_source(sid)
    return {"archived": sid}


@app.get("/api/archive")
async def api_archive() -> dict:
    return sanitize({"sources": [
        {"source_id": s["id"], "label": s["label"], "created_at": s["created_at"],
         "runs": db.count_runs(s["id"])} for s in db.list_sources(archived=True)]})


@app.post("/api/archive/{sid}/restore")
async def api_restore(sid: str) -> dict:
    if not db.restore_source(sid):
        raise HTTPException(404, "archived source not found")
    return {"restored": sid}


@app.delete("/api/archive/{sid}")
async def api_delete_permanently(sid: str) -> dict:
    """Irreversible. Works only on a source that was archived first."""
    if not db.delete_archived_source(sid):
        raise HTTPException(404, "archived source not found")
    return {"deleted": sid}


class ChannelQuery(Selection):
    limit: Optional[int] = Field(None, ge=1, le=1000)
    offset: int = Field(0, ge=0)
    sort: Literal["playlist", "score"] = "playlist"


@app.get("/api/sources/{sid}/channels")
async def api_channels(sid: str, query: Annotated[ChannelQuery, Query()]) -> dict:
    if not db.get_source(sid):
        raise HTTPException(404, "source not found")
    selection = Selection(**query.model_dump(exclude={"limit", "offset", "sort"}))
    # In a thread: a long playlist must not hold up a measurement that is running.
    return sanitize(await asyncio.to_thread(list_channels, db, cfg, sid, selection,
                                            query.limit, query.offset, query.sort == "score"))


@app.get("/api/versions")
async def api_versions(search: str = Query("", max_length=100),
                       show: Literal["all", "favorites", "similar"] = "all",
                       limit: int = Query(25, ge=1, le=100), offset: int = Query(0, ge=0)) -> dict:
    return sanitize(await asyncio.to_thread(list_versions, db, cfg, search, show, limit, offset))


@app.put("/api/versions/answer")
async def api_answer(pair: Annotated[list[Annotated[str, Field(max_length=500)]],
                                     Body(min_length=2, max_length=2)],
                     same: Optional[bool] = Body(...)) -> dict:
    """Whether two names mean the same channel; null forgets the answer."""
    a, b = sorted(pair)
    if a == b or "|" not in a or "|" not in b or is_sensitive(a) or is_sensitive(b):
        raise HTTPException(400, "Two different names are needed.")
    db.decide_names(a, b, same)
    return {"pair": [a, b], "same": same}


@app.get("/api/sources/{sid}/trend")
async def api_source_trend(sid: str) -> dict:
    if not db.get_source(sid):
        raise HTTPException(404, "source not found")
    return sanitize(await asyncio.to_thread(trend, db, cfg, sid))


@app.get("/api/sources/{sid}/channels/{channel_id}/trend")
async def api_channel_trend(sid: str, channel_id: int) -> dict:
    if not db.get_source(sid) or not db.has_channel(sid, channel_id):
        raise HTTPException(404, "channel not found")
    return sanitize(await asyncio.to_thread(trend, db, cfg, sid, channel_id))


@app.put("/api/sources/{sid}/channels/{channel_id}/separate")
async def api_separate(sid: str, channel_id: int, on: bool = Body(..., embed=True)) -> dict:
    """Take one channel out of the group its name puts it in, or put it back."""
    if not db.get_source(sid) or not db.set_separate(sid, channel_id, on):
        raise HTTPException(404, "channel not found")
    return {"channel_id": channel_id, "separate": on}


@app.put("/api/sources/{sid}/channels/{channel_id}/favorite")
async def api_favorite(sid: str, channel_id: int, on: bool = Body(..., embed=True)) -> dict:
    if not db.get_source(sid) or not db.set_favorite(sid, channel_id, on):
        raise HTTPException(404, "channel not found")
    return {"channel_id": channel_id, "favorite": on}


@app.post("/api/inventory")
async def api_inventory(
    text: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
) -> dict:
    """Offline, masked inventory of a portal/MAC dump. No network, no storage."""
    content = text or ""
    if file is not None:
        content = (await file.read()).decode("utf-8", "replace")
    if not content.strip():
        raise HTTPException(400, "No content provided.")
    filename = getattr(file, "filename", None) if file is not None else None
    return sanitize(parse_inventory(content, filename=filename))


@app.post("/api/backup")
async def api_backup(passphrase: str = Body(..., embed=True, max_length=1024)) -> Response:
    if len(passphrase) < backup.MIN_PASSPHRASE:
        raise HTTPException(
            400, f"Use a passphrase of at least {backup.MIN_PASSPHRASE} characters.")
    image = db.snapshot()
    data = await asyncio.to_thread(backup.encrypt_backup, image, passphrase=passphrase)
    name = time.strftime("iptv-backup-%Y%m%d-%H%M%S.iptvbak")
    return Response(data, media_type="application/octet-stream",
                    headers={"Content-Disposition": f"attachment; filename={name}"})


@app.post("/api/restore")
async def api_restore_backup(file: UploadFile = File(...),
                             passphrase: str = Form("", max_length=1024)) -> dict:
    """Replace all sources and results. The current data is saved first."""
    blob = await file.read()

    def read() -> dict:
        return restorable_content(backup.decrypt_backup(
            blob, passphrase=passphrase, device_key=db.cipher))
    try:
        content = await asyncio.to_thread(read)
        if jobs.busy():
            raise HTTPException(409, "A benchmark is running. Wait for it or cancel it.")
        copy = db.replace_content(content)
    except backup.BackupError as e:
        raise HTTPException(400, str(e))
    return {"sources": len(content["sources"]), "channels": len(content["channels"]),
            "results": len(content["runs"]), "safety_copy": copy.name}


@app.get("/api/export")
async def api_export(format: str = "json") -> Response:
    data = dashboard_data(db)["sources"]
    fmt = format.lower()
    if fmt == "json":
        comparison = await asyncio.to_thread(compare_sources_across, db, cfg)
        return Response(export.to_json(data, comparison), media_type="application/json",
                        headers={"Content-Disposition":
                                 "attachment; filename=iptv_report.json"})
    if fmt == "csv":
        return Response(export.to_csv(data), media_type="text/csv",
                        headers={"Content-Disposition":
                                 "attachment; filename=iptv_report.csv"})
    if fmt == "pdf":
        comparison = await asyncio.to_thread(compare_sources_across, db, cfg)
        return Response(export.to_pdf(data, comparison), media_type="application/pdf",
                        headers={"Content-Disposition":
                                 "attachment; filename=iptv_report.pdf"})
    raise HTTPException(400, "format must be json, csv or pdf")


@app.get("/api/export/playlist")
async def api_playlist_preview(favorites: bool = False,
                               min_score: float = Query(50, ge=0, le=100)) -> dict:
    """What the playlist would hold. No addresses."""
    chosen = await asyncio.to_thread(best_channels, db, cfg, favorites, min_score)
    labels = {s["id"]: s["label"] for s in db.list_sources()}
    return sanitize({"channels": sum(map(len, chosen.values())),
                     "sources": sorted(labels[s] for s in chosen if s in labels)})


@app.post("/api/export/playlist")
async def api_playlist(confirm: Literal[True] = Body(...), favorites: bool = Body(False),
                       min_score: float = Body(50, ge=0, le=100)) -> Response:
    """The only route that returns stream addresses, and so credentials."""
    text = await asyncio.to_thread(best_playlist, db, cfg, favorites, min_score)
    return Response(text, media_type="audio/x-mpegurl", headers={
        "Content-Disposition": "attachment; filename=best-channels.m3u8"})


# Serve static assets (js/css)
app.mount("/static", StaticFiles(directory=str(_STATIC)), name="static")
