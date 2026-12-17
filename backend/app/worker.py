"""Background worker: polls the SQLite job table and runs the clip pipeline.

Run with:  uv run python -m app.worker
"""

from __future__ import annotations

import logging
import signal
import time

from . import db, jobqueue
from .jobs import project_job
from .killable import CRASHED, INTERRUPTED, STOPPED, run_killable

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("clipper.worker")

_stop = False


def _handle_stop(signum, frame):  # noqa: ARG001
    global _stop
    _stop = True
    log.info("Stopping (an interrupted job resumes next time)...")


def _stopped(project_id: str, job_id: str) -> None:
    db.update_project(project_id, status="stopped", stage="Stopped", error=None, cancel_requested=0)
    jobqueue.finish(job_id, error="stopped")
    log.info("[%s] stopped by the user", project_id)


def process(job: dict) -> None:
    pid = job["project_id"]
    p = db.get_project(pid)
    if p is None:
        jobqueue.finish(job["id"], error="project deleted")
        return
    if p.get("cancel_requested"):
        _stopped(pid, job["id"])
        return

    def check() -> str | None:
        if _stop:
            return "shutdown"
        cur = db.get_project(pid)
        return "user" if cur is None or cur.get("cancel_requested") else None

    result = run_killable(project_job, (pid,), check)
    if result == STOPPED:
        _stopped(pid, job["id"])
    elif result == INTERRUPTED:
        return  # job stays 'running' and is re-queued when the worker starts again
    else:
        cur = db.get_project(pid) or {}
        if result == CRASHED and cur.get("status") == "processing":
            db.update_project(pid, status="failed", stage="Failed",
                              error="The processing step crashed unexpectedly. Press Retry.")
        failed = (db.get_project(pid) or {}).get("status") == "failed"
        jobqueue.finish(job["id"], error=(db.get_project(pid) or {}).get("error") if failed else None)


def main() -> None:
    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)
    db.init_db()
    with db.connect() as conn:  # Stop pressed while the worker was down: honour it now
        conn.execute("UPDATE projects SET status = 'stopped', stage = 'Stopped', cancel_requested = 0 "
                     "WHERE cancel_requested = 1 AND status IN ('queued', 'processing')")
        conn.execute("UPDATE jobs SET status = 'done', error = 'stopped' WHERE status IN ('queued', 'running') "
                     "AND project_id IN (SELECT id FROM projects WHERE status = 'stopped')")
    n = jobqueue.requeue_stale_running()
    if n:
        log.info("Re-queued %d interrupted job(s)", n)
    log.info("Worker ready, waiting for jobs")
    while not _stop:
        job = jobqueue.claim_next()
        if job is None:
            time.sleep(1.0)
            continue
        log.info("Job %s: project %s", job["id"], job["project_id"])
        process(job)


if __name__ == "__main__":
    main()
