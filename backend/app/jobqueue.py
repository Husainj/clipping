"""A tiny durable job queue on top of SQLite.

Kept behind these few functions so it can be swapped for Redis/Celery later
without touching the API or the pipeline.
"""

from __future__ import annotations

import time
from typing import Any

from . import db


def enqueue(project_id: str, kind: str = "process") -> str:
    job_id = db.new_id()
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO jobs (id, project_id, kind, status, created_at) VALUES (?, ?, ?, 'queued', ?)",
            (job_id, project_id, kind, time.time()),
        )
    return job_id


def claim_next() -> dict[str, Any] | None:
    """Atomically take the oldest queued job and mark it running."""
    with db.connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT * FROM jobs WHERE status = 'queued' ORDER BY created_at LIMIT 1"
        ).fetchone()
        if row is None:
            conn.execute("COMMIT")
            return None
        conn.execute(
            "UPDATE jobs SET status = 'running', attempts = attempts + 1, started_at = ? WHERE id = ?",
            (time.time(), row["id"]),
        )
        conn.execute("COMMIT")
        return dict(row)


def finish(job_id: str, error: str | None = None) -> None:
    with db.connect() as conn:
        conn.execute(
            "UPDATE jobs SET status = ?, error = ?, finished_at = ? WHERE id = ?",
            ("failed" if error else "done", error, time.time(), job_id),
        )


def requeue_stale_running() -> int:
    """On worker start, anything left 'running' was interrupted (crash / Ctrl-C) - requeue it."""
    with db.connect() as conn:
        cur = conn.execute("UPDATE jobs SET status = 'queued' WHERE status = 'running'")
        return cur.rowcount


def has_active_job(project_id: str) -> bool:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM jobs WHERE project_id = ? AND status IN ('queued', 'running') LIMIT 1",
            (project_id,),
        ).fetchone()
    return row is not None
