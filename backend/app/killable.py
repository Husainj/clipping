"""Run a job in a child process that can be stopped at any moment.

Long steps (Whisper, ffmpeg, yt-dlp, a hanging LLM request) can't be interrupted from inside
the same process, so the worker and publisher run each job in a child. The child puts itself in
its own process group, so stopping it also stops every ffmpeg / yt-dlp it started. A watchdog in
the child ends it if its parent dies, so nothing keeps running after Clipper is closed.
"""

from __future__ import annotations

import logging
import multiprocessing as mp
import os
import signal
import threading
import time
from typing import Any, Callable

log = logging.getLogger("clipper.killable")

STOPPED, INTERRUPTED, DONE, CRASHED = "stopped", "interrupted", "done", "crashed"


def _watch_parent(parent: int) -> None:
    while True:
        time.sleep(2)
        if os.getppid() != parent:  # parent is gone: take our whole group down with us
            os.killpg(os.getpgrp(), signal.SIGKILL)


def _entry(target: Callable[..., Any], args: tuple[Any, ...], parent: int) -> None:
    os.setpgrp()
    threading.Thread(target=_watch_parent, args=(parent,), daemon=True).start()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    target(*args)


def kill_group(proc: Any) -> None:
    """SIGTERM the child's process group, then SIGKILL whatever is left."""
    for sig, wait in ((signal.SIGTERM, 3.0), (signal.SIGKILL, 2.0)):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            try:
                proc.kill() if sig == signal.SIGKILL else proc.terminate()
            except Exception:
                pass
        proc.join(wait)
        if not proc.is_alive():
            return


def run_killable(target: Callable[..., Any], args: tuple[Any, ...],
                 check: Callable[[], str | None], poll: float = 0.5) -> str:
    """Run target(*args) in a child process.

    `check()` is polled while it runs: return "user" to stop it (the user pressed Stop) or
    "shutdown" (Clipper is closing). Returns STOPPED, INTERRUPTED, DONE or CRASHED.
    """
    proc = mp.get_context("spawn").Process(target=_entry, args=(target, args, os.getpid()))
    proc.start()
    while True:
        proc.join(poll)
        if not proc.is_alive():
            return DONE if proc.exitcode == 0 else CRASHED
        reason = check()
        if reason:
            kill_group(proc)
            return STOPPED if reason == "user" else INTERRUPTED
