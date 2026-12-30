"""FastAPI application — REST API + dashboard for IPTV Intelligence."""
from __future__ import annotations

from pathlib import Path
from typing import Optional

from fastapi import FastAPI, HTTPException, UploadFile, File, Form, Body
from fastapi.responses import HTMLResponse, JSONResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles

from . import __version__, export
from .config import load_config, setup_logging
from .database import DB
from .jobs import JobManager
from .net.safe_fetch import SSRFError, FetchError
from .parsers.inventory import parse_inventory_text
from .service import (import_playlist, import_playlist_from_url, run_benchmark,
                      dashboard_data)

_STATIC = Path(__file__).resolve().parent / "static"

cfg = load_config()
logger = setup_logging(cfg)
db = DB(cfg.db_path)
jobs = JobManager(db, cfg)

app = FastAPI(title="IPTV Intelligence", version=__version__)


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
    return dashboard_data(db)


@app.get("/api/sources")
async def api_sources() -> dict:
    return {"sources": db.list_sources()}


@app.post("/api/sources/import")
async def api_import(
    label: str = Form(...),
    playlist_text: Optional[str] = Form(None),
    file: Optional[UploadFile] = File(None),
) -> JSONResponse:
    text = playlist_text or ""
    if file is not None:
        text = (await file.read()).decode("utf-8", "replace")
    if not text.strip():
        raise HTTPException(400, "No playlist content provided.")
    result = import_playlist(db, label.strip() or "Untitled", text)
    return JSONResponse(result)


@app.post("/api/sources/import_url")
async def api_import_url(label: str = Form(...), url: str = Form(...)) -> JSONResponse:
    try:
        result = import_playlist_from_url(db, cfg, label.strip() or "Untitled", url.strip())
    except SSRFError as e:
        raise HTTPException(400, f"Blocked destination: {e}")
    except FetchError as e:
        raise HTTPException(400, f"Fetch failed: {e}")
    return JSONResponse(result)


@app.post("/api/sources/{sid}/benchmark")
async def api_benchmark(sid: str, sample_size: Optional[int] = Body(None, embed=True)) -> dict:
    """Start a live benchmark job and return its id (stream via SSE)."""
    try:
        job = jobs.start(sid, sample_size)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return job.snapshot()


@app.post("/api/sources/{sid}/benchmark/sync")
async def api_benchmark_sync(sid: str,
                             sample_size: Optional[int] = Body(None, embed=True)) -> dict:
    """Blocking benchmark (no live progress) — handy for scripts/tests."""
    try:
        return await run_benchmark(db, cfg, sid, sample_size=sample_size)
    except KeyError as e:
        raise HTTPException(404, str(e))


@app.get("/api/jobs/{job_id}")
async def api_job(job_id: str) -> dict:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    snap = job.snapshot()
    snap["result"] = job.result
    return snap


@app.get("/api/jobs/{job_id}/events")
async def api_job_events(job_id: str) -> StreamingResponse:
    job = jobs.get(job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return StreamingResponse(
        jobs.subscribe(job),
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
async def api_history(sid: str) -> dict:
    if not db.get_source(sid):
        raise HTTPException(404, "source not found")
    return {"runs": db.list_runs(sid)}


@app.delete("/api/sources/{sid}")
async def api_delete(sid: str) -> dict:
    db.delete_source(sid)
    return {"deleted": sid}


@app.get("/api/sources/{sid}/channels")
async def api_channels(sid: str) -> dict:
    if not db.get_source(sid):
        raise HTTPException(404, "source not found")
    return {"channels": db.get_channels(sid)}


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
    return parse_inventory_text(content)


@app.get("/api/export")
async def api_export(format: str = "json") -> Response:
    data = dashboard_data(db)["sources"]
    fmt = format.lower()
    if fmt == "json":
        return Response(export.to_json(data), media_type="application/json",
                        headers={"Content-Disposition":
                                 "attachment; filename=iptv_report.json"})
    if fmt == "csv":
        return Response(export.to_csv(data), media_type="text/csv",
                        headers={"Content-Disposition":
                                 "attachment; filename=iptv_report.csv"})
    if fmt == "pdf":
        return Response(export.to_pdf(data), media_type="application/pdf",
                        headers={"Content-Disposition":
                                 "attachment; filename=iptv_report.pdf"})
    raise HTTPException(400, "format must be json, csv or pdf")


# Serve static assets (js/css)
app.mount("/static", StaticFiles(directory=str(_STATIC)), name="static")
