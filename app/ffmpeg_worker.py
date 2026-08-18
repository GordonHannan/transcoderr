import json
import os
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import db
from .ffprobe import audit, pick_source_audio

RENDER_DEVICE = os.environ.get("VAAPI_DEVICE", "/dev/dri/renderD129")
BACKUP_TTL_DAYS = int(os.environ.get("BACKUP_TTL_DAYS", "3"))

_STOP = threading.Event()
_CURRENT_PROC: dict[int, subprocess.Popen] = {}
_CURRENT_LOCK = threading.Lock()


def _pan_downmix_stereo() -> str:
    # ATSC-style 5.1 -> 2.0 downmix. Missing input channels are treated as silent by pan.
    return "pan=stereo|FL=FL+0.707*FC+0.707*BL+0.5*SL|FR=FR+0.707*FC+0.707*BR+0.5*SR"


def _pan_downmix_2_1() -> str:
    # 2.1 layout = FL FR LFE (no center). LFE preserved from source.
    return "pan=2.1|FL=FL+0.707*FC+0.707*BL+0.5*SL|FR=FR+0.707*FC+0.707*BR+0.5*SR|LFE=LFE"


def _source_has_lfe(audio: list[dict], src_a_index: int | None) -> bool:
    if src_a_index is None:
        return False
    for a in audio:
        if a.get("index") == src_a_index:
            layout = (a.get("layout") or "").lower()
            if "lfe" in layout:
                return True
            return (a.get("channels") or 0) >= 6
    return False


def _build_cmd(job: dict, probe: dict, output_tmp: str) -> list[str]:
    opts = json.loads(job["options_json"])
    add_stereo = bool(opts.get("add_stereo", True))
    add_2_1 = bool(opts.get("add_2_1", False))
    reencode = bool(opts.get("reencode_h265", False))
    qp = int(opts.get("qp", 22))

    audio_streams = probe.get("audio", [])
    src_a = pick_source_audio(audio_streams)
    src_has_lfe = _source_has_lfe(audio_streams, src_a)

    cmd = ["ffmpeg", "-y", "-hide_banner", "-nostats"]

    if reencode:
        cmd += [
            "-hwaccel", "vaapi",
            "-hwaccel_device", RENDER_DEVICE,
            "-hwaccel_output_format", "vaapi",
        ]

    cmd += ["-i", job["source_path"]]

    # Video
    if reencode:
        # Arc A310 only exposes EncSliceLP for HEVC → -low_power 1 required.
        cmd += [
            "-map", "0:v:0",
            "-vf", "scale_vaapi=format=nv12",
            "-c:v", "hevc_vaapi",
            "-low_power", "1",
            "-qp", str(qp),
            "-profile:v", "main",
        ]
    else:
        cmd += ["-map", "0:v", "-c:v", "copy"]

    # Copy each existing audio stream explicitly so each has exactly one -c:a:N spec (no collisions).
    out_a_idx = 0
    for a in audio_streams:
        cmd += ["-map", f"0:{a['index']}", f"-c:a:{out_a_idx}", "copy"]
        out_a_idx += 1

    if src_a is not None and add_stereo:
        cmd += [
            "-map", f"0:{src_a}",
            f"-c:a:{out_a_idx}", "aac",
            f"-b:a:{out_a_idx}", "192k",
            f"-filter:a:{out_a_idx}", _pan_downmix_stereo(),
            f"-metadata:s:a:{out_a_idx}", "title=Stereo Downmix",
            f"-metadata:s:a:{out_a_idx}", "language=eng",
            f"-disposition:a:{out_a_idx}", "0",
        ]
        out_a_idx += 1

    if src_a is not None and add_2_1 and src_has_lfe:
        cmd += [
            "-map", f"0:{src_a}",
            f"-c:a:{out_a_idx}", "aac",
            f"-b:a:{out_a_idx}", "224k",
            f"-filter:a:{out_a_idx}", _pan_downmix_2_1(),
            f"-metadata:s:a:{out_a_idx}", "title=2.1 Downmix",
            f"-metadata:s:a:{out_a_idx}", "language=eng",
            f"-disposition:a:{out_a_idx}", "0",
        ]
        out_a_idx += 1

    # Subtitles + attachments
    cmd += ["-map", "0:s?", "-c:s", "copy", "-map", "0:t?"]

    # Progress on stderr; we parse the "out_time_us=" lines. Force output to matroska.
    cmd += ["-f", "matroska", "-progress", "pipe:2", output_tmp]
    return cmd


def _sweep_backups(root: Path):
    """Delete .bak.<ts> files older than BACKUP_TTL_DAYS."""
    cutoff = time.time() - BACKUP_TTL_DAYS * 86400
    try:
        for p in root.rglob("*.bak.*"):
            try:
                if p.is_file() and p.stat().st_mtime < cutoff:
                    p.unlink()
            except OSError:
                continue
    except Exception:
        pass


def _run_job(job: dict):
    job_id = job["id"]
    src = job["source_path"]
    src_path = Path(src)
    db.update_job(job_id, status="running", started_at=time.time(), stage="probing")

    if not src_path.exists():
        db.update_job(job_id, status="failed", error="source not found", completed_at=time.time())
        return

    probe = audit(src, force=True)
    duration = (probe.get("duration_s") or 0) or 1

    output_tmp = str(src_path.with_suffix(src_path.suffix + ".transcoding.mkv"))
    final_mkv = str(src_path.with_suffix(".mkv"))
    backup_path = f"{src}.bak.{int(time.time())}"

    cmd = _build_cmd(job, probe, output_tmp)
    db.update_job(job_id, stage="encoding", log_tail=" ".join(shlex.quote(c) for c in cmd)[:4000])

    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, bufsize=1)
    with _CURRENT_LOCK:
        _CURRENT_PROC[job_id] = proc

    log_tail: list[str] = []
    try:
        for line in proc.stderr:
            line = line.rstrip()
            if not line:
                continue
            if line.startswith("out_time_us="):
                try:
                    us = int(line.split("=", 1)[1])
                    pct = min(100.0, (us / 1_000_000) / duration * 100.0)
                    db.update_job(job_id, progress=pct)
                except ValueError:
                    pass
            elif line.startswith("progress="):
                pass
            else:
                log_tail.append(line)
                if len(log_tail) > 40:
                    log_tail = log_tail[-40:]
                db.update_job(job_id, log_tail="\n".join(log_tail))
        rc = proc.wait()
    finally:
        with _CURRENT_LOCK:
            _CURRENT_PROC.pop(job_id, None)

    if rc != 0:
        db.update_job(
            job_id, status="failed",
            error=f"ffmpeg exit {rc}",
            log_tail="\n".join(log_tail[-40:]),
            completed_at=time.time(),
        )
        try:
            os.remove(output_tmp)
        except OSError:
            pass
        return

    db.update_job(job_id, stage="finalizing", progress=99.0)
    try:
        shutil.move(src, backup_path)
        shutil.move(output_tmp, final_mkv)
    except OSError as e:
        db.update_job(job_id, status="failed", error=f"finalize: {e}", completed_at=time.time())
        return

    db.update_job(
        job_id, status="completed", progress=100.0,
        stage="done", backup_path=backup_path, completed_at=time.time(),
    )


def worker_loop():
    """Run forever: process queued jobs one at a time, sweep backups hourly."""
    last_sweep = 0
    while not _STOP.is_set():
        now = time.time()
        if now - last_sweep > 3600:
            for root in _media_roots():
                _sweep_backups(Path(root))
            last_sweep = now
        job = db.next_queued()
        if not job:
            time.sleep(3)
            continue
        try:
            _run_job(job)
        except Exception as e:
            db.update_job(job["id"], status="failed", error=repr(e), completed_at=time.time())


def _media_roots() -> list[str]:
    val = os.environ.get("MEDIA_ROOTS", "/plex")
    return [r for r in val.split(":") if r]


def cancel(job_id: int) -> bool:
    with _CURRENT_LOCK:
        proc = _CURRENT_PROC.get(job_id)
    if proc:
        proc.terminate()
        return True
    return False


def start_worker():
    t = threading.Thread(target=worker_loop, name="transcode-worker", daemon=True)
    t.start()
    return t
