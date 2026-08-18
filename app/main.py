import asyncio
import json
import time
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import db, ffmpeg_worker, ffprobe, plex_client

app = FastAPI(title="transcoderr")
templates = Jinja2Templates(directory="templates")

STATIC_DIR = Path(__file__).parent / "static"
if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.on_event("startup")
def _startup():
    db.init()
    ffmpeg_worker.start_worker()


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    try:
        libs = plex_client.libraries()
        err = None
    except Exception as e:
        libs = []
        err = str(e)
    return templates.TemplateResponse(
        "libraries.html",
        {"request": request, "libraries": libs, "error": err},
    )


@app.get("/library/{key}", response_class=HTMLResponse)
def library(request: Request, key: int, filter: str = "all", q: str = ""):
    try:
        items = plex_client.library_items(key)
    except Exception as e:
        raise HTTPException(500, f"plex: {e}")
    # Attach cached audit info
    for it in items:
        a = db.get_audit(it["path"])
        it["audit"] = a
    if filter == "missing_stereo":
        items = [i for i in items if i["audit"] and not i["audit"]["has_stereo"]]
    elif filter == "not_h265":
        items = [i for i in items if (i.get("video_codec") or "").lower() not in ("hevc", "h265")]
    elif filter == "unaudited":
        items = [i for i in items if not i["audit"]]
    if q:
        ql = q.lower()
        items = [i for i in items if ql in (i["title"] or "").lower()]
    return templates.TemplateResponse(
        "library.html",
        {"request": request, "key": key, "items": items, "filter": filter, "q": q},
    )


@app.post("/api/scan/{key}")
def api_scan(key: int, limit: int = 0):
    """Force ffprobe all items in library (or first N). Returns counts."""
    items = plex_client.library_items(key, limit=limit or None)
    audited = 0
    for it in items:
        try:
            ffprobe.audit(it["path"], force=False)
            audited += 1
        except Exception:
            continue
    return {"total": len(items), "audited": audited}


@app.post("/api/audit-one")
def api_audit_one(path: str = Form(...)):
    result = ffprobe.audit(path, force=True)
    return JSONResponse(result if isinstance(result, dict) else {"error": "unknown"})


@app.post("/api/jobs")
async def api_enqueue(request: Request):
    form = await request.form()
    paths = form.getlist("path")
    titles = form.getlist("title")
    options = {
        "add_stereo": form.get("add_stereo") == "on",
        "add_2_1": form.get("add_2_1") == "on",
        "reencode_h265": form.get("reencode_h265") == "on",
        "qp": int(form.get("qp") or 22),
    }
    if not paths:
        raise HTTPException(400, "no items selected")
    now = time.time()
    ids = []
    for p, t in zip(paths, titles or [""] * len(paths)):
        ids.append(db.enqueue_job(p, t or Path(p).name, options, now))
    return RedirectResponse(url="/jobs", status_code=303)


@app.get("/jobs", response_class=HTMLResponse)
def jobs(request: Request):
    return templates.TemplateResponse(
        "jobs.html",
        {"request": request, "jobs": db.list_jobs()},
    )


@app.get("/api/jobs")
def api_jobs():
    return db.list_jobs()


@app.get("/api/jobs/stream")
async def jobs_stream():
    async def gen():
        last_snapshot = None
        while True:
            snapshot = db.list_jobs(limit=50)
            payload = json.dumps(snapshot, default=str)
            if payload != last_snapshot:
                yield f"data: {payload}\n\n"
                last_snapshot = payload
            await asyncio.sleep(1.5)
    return StreamingResponse(gen(), media_type="text/event-stream")


@app.post("/api/jobs/{job_id}/cancel")
def cancel_job(job_id: int):
    ok = ffmpeg_worker.cancel(job_id)
    if ok:
        db.update_job(job_id, status="cancelled", completed_at=time.time())
    return {"cancelled": ok}
