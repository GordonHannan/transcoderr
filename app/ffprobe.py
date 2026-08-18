import json
import subprocess
import time
from pathlib import Path

from . import db


def probe(path: str) -> dict:
    """Run ffprobe and return {duration_s, v_codec, v_height, audio: [{index, codec, channels, layout, title, language}]}."""
    cmd = [
        "ffprobe", "-v", "error", "-print_format", "json",
        "-show_format", "-show_streams", path,
    ]
    try:
        raw = subprocess.check_output(cmd, timeout=60)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        return {"error": str(e), "audio": []}
    data = json.loads(raw)
    fmt = data.get("format", {})
    duration = float(fmt.get("duration", 0.0)) or None
    v_codec = None
    v_height = None
    audio = []
    for s in data.get("streams", []):
        st_type = s.get("codec_type")
        if st_type == "video" and v_codec is None:
            v_codec = s.get("codec_name")
            v_height = s.get("height")
        elif st_type == "audio":
            tags = s.get("tags") or {}
            audio.append({
                "index": s.get("index"),
                "codec": s.get("codec_name"),
                "channels": s.get("channels"),
                "layout": s.get("channel_layout"),
                "title": tags.get("title"),
                "language": tags.get("language"),
            })
    return {
        "duration_s": duration,
        "v_codec": v_codec,
        "v_height": v_height,
        "audio": audio,
    }


def audit(path: str, force: bool = False) -> dict:
    """Probe file, caching by (path, mtime, size). Returns audit dict from DB."""
    p = Path(path)
    if not p.exists():
        return {"error": "not_found", "audio": []}
    st = p.stat()
    if not force:
        cached = db.get_audit(path)
        if cached and cached["mtime"] == st.st_mtime and cached["size"] == st.st_size:
            return cached
    result = probe(path)
    if "error" not in result:
        db.upsert_audit(path, st.st_mtime, st.st_size, result, time.time())
        return db.get_audit(path)
    return {**result, "path": path}


def pick_source_audio(audio: list[dict]) -> int | None:
    """Choose which input audio stream to downmix from. Prefer highest-channel English, else highest-channel."""
    if not audio:
        return None
    def score(a):
        lang = (a.get("language") or "").lower()
        eng_bonus = 1000 if lang in ("eng", "en") else 0
        ch = a.get("channels") or 0
        return eng_bonus + ch
    best = max(audio, key=score)
    return best.get("index")
