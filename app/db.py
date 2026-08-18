import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

_LOCK = threading.RLock()
_DB_PATH = Path("/data/transcoderr.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS file_audit (
    path TEXT PRIMARY KEY,
    mtime REAL NOT NULL,
    size INTEGER NOT NULL,
    duration_s REAL,
    v_codec TEXT,
    v_height INTEGER,
    audio_json TEXT NOT NULL,
    has_stereo INTEGER NOT NULL,
    has_multichannel INTEGER NOT NULL,
    audited_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_path TEXT NOT NULL,
    display_title TEXT NOT NULL,
    options_json TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'queued',
    progress REAL NOT NULL DEFAULT 0.0,
    stage TEXT,
    log_tail TEXT,
    backup_path TEXT,
    error TEXT,
    created_at REAL NOT NULL,
    started_at REAL,
    completed_at REAL
);

CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC);
"""


def init():
    _DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with connect() as c:
        c.executescript(SCHEMA)


@contextmanager
def connect():
    with _LOCK:
        conn = sqlite3.connect(_DB_PATH, isolation_level=None, timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
        finally:
            conn.close()


def upsert_audit(path: str, mtime: float, size: int, probe: dict, audited_at: float):
    audio = probe.get("audio", [])
    has_stereo = 1 if any(a.get("channels") == 2 for a in audio) else 0
    has_multi = 1 if any((a.get("channels") or 0) >= 6 for a in audio) else 0
    with connect() as c:
        c.execute(
            """INSERT INTO file_audit(path, mtime, size, duration_s, v_codec, v_height,
                    audio_json, has_stereo, has_multichannel, audited_at)
               VALUES(?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(path) DO UPDATE SET
                    mtime=excluded.mtime, size=excluded.size, duration_s=excluded.duration_s,
                    v_codec=excluded.v_codec, v_height=excluded.v_height,
                    audio_json=excluded.audio_json, has_stereo=excluded.has_stereo,
                    has_multichannel=excluded.has_multichannel, audited_at=excluded.audited_at""",
            (
                path, mtime, size,
                probe.get("duration_s"), probe.get("v_codec"), probe.get("v_height"),
                json.dumps(audio), has_stereo, has_multi, audited_at,
            ),
        )


def get_audit(path: str) -> dict | None:
    with connect() as c:
        row = c.execute("SELECT * FROM file_audit WHERE path=?", (path,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["audio"] = json.loads(d.pop("audio_json") or "[]")
    return d


def enqueue_job(source_path: str, display_title: str, options: dict, created_at: float) -> int:
    with connect() as c:
        cur = c.execute(
            "INSERT INTO jobs(source_path, display_title, options_json, created_at) VALUES(?,?,?,?)",
            (source_path, display_title, json.dumps(options), created_at),
        )
        return cur.lastrowid


def next_queued() -> dict | None:
    with connect() as c:
        row = c.execute(
            "SELECT * FROM jobs WHERE status='queued' ORDER BY id ASC LIMIT 1"
        ).fetchone()
    return dict(row) if row else None


def update_job(job_id: int, **fields):
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    with connect() as c:
        c.execute(f"UPDATE jobs SET {cols} WHERE id=?", (*fields.values(), job_id))


def list_jobs(limit: int = 200) -> list[dict]:
    with connect() as c:
        rows = c.execute(
            "SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def get_job(job_id: int) -> dict | None:
    with connect() as c:
        row = c.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return dict(row) if row else None
