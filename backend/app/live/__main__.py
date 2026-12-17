"""Live-stream manager: records and clips live streams, separate from the VOD worker.

Run with:  uv run python -m app.live

Picks up projects with status 'live', runs one LiveSession per stream (up to
CLIPPER_LIVE_MAX_SESSIONS), and resumes interrupted sessions after a restart.
"""

from __future__ import annotations

import logging
import signal
import time

from .. import db
from ..config import settings
from .session import LiveSession

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("clipper.live")

_stop = False


def _handle_stop(signum, frame):  # noqa: ARG001
    global _stop
    _stop = True


def main() -> None:
    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)
    db.init_db()
    sessions: dict[str, LiveSession] = {}
    log.info("Live manager ready (max %d streams at once)", settings.live_max_sessions)
    while not _stop:
        for pid in [p for p, s in sessions.items() if s.finished.is_set()]:
            sessions.pop(pid).join(1)
        for row in db.active_live_sessions():
            pid = row["project_id"]
            if pid in sessions:
                continue
            if len(sessions) >= settings.live_max_sessions:
                db.update_live(pid, message=f"Waiting: {settings.live_max_sessions} streams are already being recorded.")
                continue
            try:
                s = LiveSession(pid)
                s.start()
                sessions[pid] = s
            except Exception as e:
                log.exception("[%s] could not start live session", pid)
                db.update_live(pid, state="error", message=str(e)[:300])
                db.update_project(pid, status="failed", stage="Failed", error=f"Could not start recording: {e}"[:500])
        time.sleep(2.0)

    log.info("Live manager stopping; sessions will resume on next start")
    for s in sessions.values():
        s.shutdown()
    for s in sessions.values():
        s.join(10)


if __name__ == "__main__":
    main()
