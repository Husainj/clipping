"""Publisher process: prepares posts and uploads them to YouTube.

Run with:  uv run python -m app.publish   (scripts/dev.sh starts it)

Two worker threads, so a slow download never holds up an upload the user is waiting for. Each
prepare/upload runs in a child process, so the Stop button can end it immediately.
"""

from __future__ import annotations

import logging
import signal
import threading
import traceback
from typing import Callable

from .. import db
from ..killable import CRASHED, INTERRUPTED, STOPPED, run_killable
from . import REQUEUE
from .jobs import check_scheduled, do_prepare, do_upload

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("clipper.publish")

stop = threading.Event()


def _prepare_stopped(post: dict) -> None:
    db.update_post(post["id"], status="stopped", stage="Stopped", progress=0, error=None, cancel_requested=0)


def _upload_stopped(post: dict) -> None:
    db.update_post(post["id"], status="ready", stage="Upload stopped", progress=0, cancel_requested=0,
                   error="Upload stopped. Nothing was posted to YouTube.")


def schedule_loop() -> None:
    while not stop.is_set():
        try:
            check_scheduled()
        except Exception:
            log.error("schedule check failed:\n%s", traceback.format_exc())
        stop.wait(300)


def loop(from_status: str, busy_status: str, target: Callable[[dict], None],
         on_stop: Callable[[dict], None]) -> None:
    while not stop.is_set():
        post = db.claim_post(from_status, busy_status)
        if post is None:
            stop.wait(1.0)
            continue
        pid = post["id"]

        def check() -> str | None:
            if stop.is_set():
                return "shutdown"
            cur = db.get_post(pid)
            return "user" if cur is None or cur.get("cancel_requested") else None

        result = run_killable(target, (post,), check)
        if result == STOPPED:
            log.info("[post %s] stopped by the user", pid)
            if db.get_post(pid):
                on_stop(post)
        elif result == CRASHED and (db.get_post(pid) or {}).get("status") == busy_status:
            db.update_post(pid, status="failed" if busy_status == "preparing" else "ready", stage="Failed",
                           error="This step crashed unexpectedly. Try again.")
        # INTERRUPTED (Clipper closing): left as-is, re-queued on the next start


def main() -> None:
    db.init_db()
    with db.connect() as conn:  # Stop pressed while the publisher was down: honour it now
        conn.execute("UPDATE posts SET status = 'stopped', stage = 'Stopped', cancel_requested = 0 "
                     "WHERE cancel_requested = 1 AND status = 'preparing'")
        conn.execute("UPDATE posts SET status = 'ready', stage = 'Upload stopped', cancel_requested = 0, "
                     "error = 'Upload stopped. Nothing was posted to YouTube.' "
                     "WHERE cancel_requested = 1 AND status = 'uploading'")
    n = db.requeue_posts(REQUEUE)
    if n:
        log.info("Re-queued %d interrupted post(s)", n)

    def handle(signum, frame):  # noqa: ARG001
        log.info("Stopping publisher...")
        stop.set()

    signal.signal(signal.SIGINT, handle)
    signal.signal(signal.SIGTERM, handle)
    threads = [
        threading.Thread(target=loop, args=("queued", "preparing", do_prepare, _prepare_stopped),
                         name="prepare", daemon=True),
        threading.Thread(target=loop, args=("upload_queued", "uploading", do_upload, _upload_stopped),
                         name="upload", daemon=True),
        threading.Thread(target=schedule_loop, name="schedule", daemon=True),
    ]
    for t in threads:
        t.start()
    log.info("Publisher ready")
    while not stop.is_set():
        stop.wait(0.5)
    for t in threads:
        t.join(timeout=10)


if __name__ == "__main__":
    main()
