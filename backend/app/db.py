"""SQLite persistence: projects, clips and the job table that acts as our queue."""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import contextmanager
from typing import Any, Iterator

from .config import settings

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id          TEXT PRIMARY KEY,
    source_url  TEXT NOT NULL,
    title       TEXT,
    duration_s  REAL,
    thumbnail   TEXT,
    status      TEXT NOT NULL DEFAULT 'queued',   -- queued | processing | done | failed
    stage       TEXT,                             -- human readable current step
    progress    REAL NOT NULL DEFAULT 0,          -- 0..1
    error       TEXT,
    max_clips   INTEGER NOT NULL,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS clips (
    id            TEXT PRIMARY KEY,
    project_id    TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    rank          INTEGER NOT NULL,
    start_s       REAL NOT NULL,
    end_s         REAL NOT NULL,
    title         TEXT,
    hook          TEXT,
    reason        TEXT,
    category      TEXT,
    transcript    TEXT,
    score         REAL,
    scores_json   TEXT,
    video_path    TEXT,     -- relative to data_dir
    srt_path      TEXT,
    thumb_path    TEXT,
    created_at    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id           TEXT PRIMARY KEY,
    project_id   TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    kind         TEXT NOT NULL,
    status       TEXT NOT NULL DEFAULT 'queued',  -- queued | running | done | failed
    attempts     INTEGER NOT NULL DEFAULT 0,
    error        TEXT,
    created_at   REAL NOT NULL,
    started_at   REAL,
    finished_at  REAL
);

CREATE TABLE IF NOT EXISTS live_sessions (
    project_id     TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
    state          TEXT NOT NULL DEFAULT 'starting',  -- starting | recording | reconnecting | stopping | ended | error
    auto_clips     INTEGER NOT NULL DEFAULT 1,
    stop_requested INTEGER NOT NULL DEFAULT 0,
    recorded_s     REAL NOT NULL DEFAULT 0,           -- seconds of stream captured so far
    transcribed_s  REAL NOT NULL DEFAULT 0,           -- transcript is complete up to here
    chat_ok        INTEGER NOT NULL DEFAULT 0,
    chat_rate      REAL,                              -- chat messages per minute (last minute)
    tail_json      TEXT,                              -- most recent transcript lines for the UI
    message        TEXT,                              -- status detail or error
    started_at     REAL,
    heartbeat_at   REAL,
    ended_at       REAL
);

CREATE TABLE IF NOT EXISTS clip_requests (
    id          TEXT PRIMARY KEY,
    project_id  TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
    at_s        REAL NOT NULL,      -- stream time when the user pressed "Clip that"
    length_s    REAL NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending | working | done | failed
    error       TEXT,
    clip_id     TEXT,
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS posts (
    id             TEXT PRIMARY KEY,
    source         TEXT NOT NULL,                     -- link | clip
    source_url     TEXT,
    project_id     TEXT,                              -- for clips (kept if the project is deleted)
    clip_id        TEXT,
    status         TEXT NOT NULL DEFAULT 'queued',    -- see app/publish/__init__.py
    stage          TEXT,
    progress       REAL NOT NULL DEFAULT 0,
    error          TEXT,
    video_path     TEXT,                              -- relative to data_dir
    thumb_path     TEXT,
    duration_s     REAL,
    width          INTEGER,
    height         INTEGER,
    orig_title     TEXT,
    orig_caption   TEXT,
    uploader       TEXT,
    language       TEXT,
    title          TEXT,
    description    TEXT,
    tags_json      TEXT,
    category_id    TEXT,
    privacy        TEXT NOT NULL DEFAULT 'public',    -- public | unlisted | private
    made_for_kids  INTEGER NOT NULL DEFAULT 0,
    add_credit     INTEGER NOT NULL DEFAULT 1,
    youtube_id     TEXT,
    youtube_url    TEXT,
    actual_privacy TEXT,                              -- what YouTube reports after upload
    created_at     REAL NOT NULL,
    updated_at     REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_posts_status ON posts(status, created_at);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status, created_at);
CREATE INDEX IF NOT EXISTS idx_clips_project ON clips(project_id, rank);
"""


def new_id() -> str:
    return uuid.uuid4().hex[:12]


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.db_path, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def connect() -> Iterator[sqlite3.Connection]:
    conn = _connect()
    try:
        yield conn
    finally:
        conn.close()


# Columns added after the first release; added in place so existing databases keep working.
MIGRATIONS = {
    "projects": {"kind": "TEXT NOT NULL DEFAULT 'vod'",        # vod | live
                 "cancel_requested": "INTEGER NOT NULL DEFAULT 0",   # user pressed Stop while processing
                 "range_start_s": "REAL",                            # only this part of the video (source time)
                 "range_end_s": "REAL"},
    "clips": {"origin": "TEXT NOT NULL DEFAULT 'vod'"},         # vod | live_auto | live_manual
    "posts": {"publish_at": "REAL",                             # scheduled publish time (unix, UTC); NULL = now
              "cancel_requested": "INTEGER NOT NULL DEFAULT 0"},
}


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)
        for table, cols in MIGRATIONS.items():
            have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
            for col, ddl in cols.items():
                if col not in have:
                    conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {ddl}")


def row_to_dict(row: sqlite3.Row | None) -> dict[str, Any] | None:
    return dict(row) if row is not None else None


# ---------------------------------------------------------------- projects

def create_project(source_url: str, max_clips: int, kind: str = "vod", title: str | None = None,
                   thumbnail: str | None = None, duration_s: float | None = None,
                   range_start_s: float | None = None, range_end_s: float | None = None) -> dict[str, Any]:
    now = time.time()
    pid = new_id()
    status, stage = ("live", "Connecting to stream") if kind == "live" else ("queued", "Waiting in queue")
    with connect() as conn:
        conn.execute(
            "INSERT INTO projects (id, source_url, kind, title, thumbnail, duration_s, status, stage, max_clips,"
            " range_start_s, range_end_s, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (pid, source_url, kind, title, thumbnail, duration_s, status, stage, max_clips, range_start_s, range_end_s,
             now, now),
        )
        if kind == "live":
            conn.execute("INSERT INTO live_sessions (project_id, started_at) VALUES (?, ?)", (pid, now))
    return get_project(pid)  # type: ignore[return-value]


def get_project(project_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        return row_to_dict(conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone())


def list_projects() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute("SELECT * FROM projects ORDER BY created_at DESC").fetchall()
    return [dict(r) for r in rows]


def update_project(project_id: str, **fields: Any) -> None:
    if not fields:
        return
    fields["updated_at"] = time.time()
    cols = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE projects SET {cols} WHERE id = ?", (*fields.values(), project_id))


def delete_project(project_id: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM projects WHERE id = ?", (project_id,))


# ------------------------------------------------------------------- clips

def _insert_clip(conn: sqlite3.Connection, project_id: str, c: dict[str, Any], origin: str, now: float) -> None:
    conn.execute(
        "INSERT INTO clips (id, project_id, rank, start_s, end_s, title, hook, reason, category,"
        " transcript, score, scores_json, video_path, srt_path, thumb_path, origin, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            c["id"], project_id, c["rank"], c["start_s"], c["end_s"], c.get("title"),
            c.get("hook"), c.get("reason"), c.get("category"), c.get("transcript"),
            c.get("score"), json.dumps(c.get("scores") or {}), c.get("video_path"),
            c.get("srt_path"), c.get("thumb_path"), origin, now,
        ),
    )


def replace_clips(project_id: str, clips: list[dict[str, Any]]) -> None:
    """Replace the pipeline's ("vod") clips. Clips made during a live stream are kept."""
    now = time.time()
    with connect() as conn:
        conn.execute("BEGIN")
        conn.execute("DELETE FROM clips WHERE project_id = ? AND origin = 'vod'", (project_id,))
        for c in clips:
            _insert_clip(conn, project_id, c, "vod", now)
        conn.execute("COMMIT")


def add_clip(project_id: str, clip: dict[str, Any], origin: str) -> None:
    with connect() as conn:
        _insert_clip(conn, project_id, clip, origin, time.time())


def clip_ids(project_id: str, origin: str | None = None) -> list[str]:
    q, args = "SELECT id FROM clips WHERE project_id = ?", [project_id]
    if origin:
        q += " AND origin = ?"
        args.append(origin)
    with connect() as conn:
        return [r["id"] for r in conn.execute(q, args)]


def list_clips(project_id: str) -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM clips WHERE project_id = ? ORDER BY origin = 'vod' DESC, rank", (project_id,)
        ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["scores"] = json.loads(d.pop("scores_json") or "{}")
        out.append(d)
    return out


# ------------------------------------------------------------- live sessions

def get_live(project_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        return row_to_dict(conn.execute("SELECT * FROM live_sessions WHERE project_id = ?", (project_id,)).fetchone())


def update_live(project_id: str, **fields: Any) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE live_sessions SET {cols} WHERE project_id = ?", (*fields.values(), project_id))


def active_live_sessions() -> list[dict[str, Any]]:
    with connect() as conn:
        rows = conn.execute(
            "SELECT s.* FROM live_sessions s JOIN projects p ON p.id = s.project_id"
            " WHERE p.status = 'live' AND s.state NOT IN ('ended', 'error') ORDER BY s.started_at"
        ).fetchall()
    return [dict(r) for r in rows]


def add_clip_request(project_id: str, at_s: float, length_s: float) -> dict[str, Any]:
    rid = new_id()
    with connect() as conn:
        conn.execute(
            "INSERT INTO clip_requests (id, project_id, at_s, length_s, created_at) VALUES (?, ?, ?, ?, ?)",
            (rid, project_id, at_s, length_s, time.time()),
        )
        return dict(conn.execute("SELECT * FROM clip_requests WHERE id = ?", (rid,)).fetchone())


def list_clip_requests(project_id: str, statuses: tuple[str, ...] = ("pending", "working", "failed")) -> list[dict[str, Any]]:
    marks = ",".join("?" * len(statuses))
    with connect() as conn:
        rows = conn.execute(
            f"SELECT * FROM clip_requests WHERE project_id = ? AND status IN ({marks}) ORDER BY created_at",
            (project_id, *statuses),
        ).fetchall()
    return [dict(r) for r in rows]


def update_clip_request(request_id: str, **fields: Any) -> None:
    cols = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE clip_requests SET {cols} WHERE id = ?", (*fields.values(), request_id))


# ------------------------------------------------------------------- posts

def create_post(source: str, **fields: Any) -> dict[str, Any]:
    now = time.time()
    row = {"id": new_id(), "source": source, "status": "queued", "stage": "Waiting to start",
           "privacy": settings.default_privacy, "created_at": now, "updated_at": now, **fields}
    cols = ", ".join(row)
    with connect() as conn:
        conn.execute(f"INSERT INTO posts ({cols}) VALUES ({', '.join('?' * len(row))})", list(row.values()))
    return get_post(row["id"])  # type: ignore[return-value]


def get_post(post_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        return row_to_dict(conn.execute("SELECT * FROM posts WHERE id = ?", (post_id,)).fetchone())


def list_posts() -> list[dict[str, Any]]:
    with connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM posts ORDER BY created_at DESC")]


def update_post(post_id: str, **fields: Any) -> None:
    fields["updated_at"] = time.time()
    sets = ", ".join(f"{k} = ?" for k in fields)
    with connect() as conn:
        conn.execute(f"UPDATE posts SET {sets} WHERE id = ?", [*fields.values(), post_id])


def delete_post(post_id: str) -> None:
    with connect() as conn:
        conn.execute("DELETE FROM posts WHERE id = ?", (post_id,))


def claim_post(from_status: str, to_status: str) -> dict[str, Any] | None:
    """Atomically move the oldest post in `from_status` to `to_status` and return it."""
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT id FROM posts WHERE status = ? ORDER BY updated_at LIMIT 1",
                           (from_status,)).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return None
        conn.execute("UPDATE posts SET status = ?, error = NULL, updated_at = ? WHERE id = ?",
                     (to_status, time.time(), row["id"]))
        conn.execute("COMMIT")
    return get_post(row["id"])


def requeue_posts(mapping: dict[str, str]) -> int:
    """After a crash/restart: put posts that were mid-step back in their queue."""
    n = 0
    with connect() as conn:
        for busy, queue in mapping.items():
            n += conn.execute("UPDATE posts SET status = ?, updated_at = ? WHERE status = ?",
                              (queue, time.time(), busy)).rowcount
    return n


def find_uploaded(source_url: str, exclude_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        return row_to_dict(conn.execute(
            "SELECT * FROM posts WHERE source_url = ? AND id != ? AND youtube_id IS NOT NULL "
            "ORDER BY created_at DESC LIMIT 1", (source_url, exclude_id)).fetchone())


def get_clip(clip_id: str) -> dict[str, Any] | None:
    with connect() as conn:
        return row_to_dict(conn.execute("SELECT * FROM clips WHERE id = ?", (clip_id,)).fetchone())


def scheduled_times(exclude_id: str | None = None) -> list[float]:
    """Publish times already taken by scheduled (or about-to-be scheduled) posts."""
    with connect() as conn:
        rows = conn.execute("SELECT id, publish_at FROM posts WHERE publish_at IS NOT NULL AND status NOT IN "
                            "('failed', 'locked_private')").fetchall()
    return [r["publish_at"] for r in rows if r["id"] != exclude_id]


def due_scheduled(before: float) -> list[dict[str, Any]]:
    with connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM posts WHERE status = 'scheduled' AND publish_at < ? ORDER BY publish_at", (before,))]


# ---------------------------------------------------------------- stopping

def cancel_project(project_id: str) -> str:
    """User pressed Stop. Returns what happened: "stopped" (it hadn't started), "stopping"
    (the worker will kill it), "live" (caller stops the recording) or "idle" (nothing to stop)."""
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        p = conn.execute("SELECT status FROM projects WHERE id = ?", (project_id,)).fetchone()
        if p is None or p["status"] not in ("queued", "processing", "live"):
            conn.execute("COMMIT")
            return "idle"
        if p["status"] == "live":
            conn.execute("COMMIT")
            return "live"
        conn.execute("UPDATE jobs SET status = 'done', error = 'stopped', finished_at = ? "
                     "WHERE project_id = ? AND status = 'queued'", (time.time(), project_id))
        running = conn.execute("SELECT 1 FROM jobs WHERE project_id = ? AND status = 'running'",
                               (project_id,)).fetchone()
        if running:
            conn.execute("UPDATE projects SET cancel_requested = 1, stage = 'Stopping…', updated_at = ? WHERE id = ?",
                         (time.time(), project_id))
            outcome = "stopping"
        else:
            conn.execute("UPDATE projects SET status = 'stopped', stage = 'Stopped', cancel_requested = 0, "
                         "updated_at = ? WHERE id = ?", (time.time(), project_id))
            outcome = "stopped"
        conn.execute("COMMIT")
    return outcome


def cancel_post(post_id: str) -> str:
    """User pressed Stop on a post. Same outcomes as cancel_project (minus "live")."""
    now = time.time()
    with connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        p = conn.execute("SELECT status FROM posts WHERE id = ?", (post_id,)).fetchone()
        status = p["status"] if p else None
        if status == "queued":
            conn.execute("UPDATE posts SET status = 'stopped', stage = 'Stopped', updated_at = ? WHERE id = ?",
                         (now, post_id))
            outcome = "stopped"
        elif status == "upload_queued":
            conn.execute("UPDATE posts SET status = 'ready', stage = 'Upload cancelled', error = ?, updated_at = ? "
                         "WHERE id = ?", ("Upload cancelled. Nothing was posted to YouTube.", now, post_id))
            outcome = "stopped"
        elif status in ("preparing", "uploading"):
            conn.execute("UPDATE posts SET cancel_requested = 1, stage = 'Stopping…', updated_at = ? WHERE id = ?",
                         (now, post_id))
            outcome = "stopping"
        else:
            outcome = "idle"
        conn.execute("COMMIT")
    return outcome


def active_items() -> dict[str, list[dict[str, Any]]]:
    with connect() as conn:
        projects = [dict(r) for r in conn.execute(
            "SELECT * FROM projects WHERE status IN ('queued', 'processing', 'live') ORDER BY created_at")]
        posts = [dict(r) for r in conn.execute(
            "SELECT * FROM posts WHERE status IN ('queued', 'preparing', 'upload_queued', 'uploading') "
            "ORDER BY created_at")]
    return {"projects": projects, "posts": posts}
