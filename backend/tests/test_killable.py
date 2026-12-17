import os
import subprocess
import time
from pathlib import Path

from app.killable import CRASHED, DONE, INTERRUPTED, STOPPED, run_killable


def _sleepy(marker: str) -> None:
    """Starts a grandchild (like ffmpeg) and records its pid, then waits."""
    child = subprocess.Popen(["sleep", "30"])
    Path(marker).write_text(str(child.pid))
    child.wait()


def _ok() -> None:
    pass


def _boom() -> None:
    raise SystemExit(3)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    # a zombie still "exists"; ask ps for its state
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return bool(out) and not out.startswith("Z")


def test_stop_kills_child_and_grandchildren(tmp_path):
    marker = tmp_path / "pid"
    t0 = time.time()

    def check():
        return "user" if marker.exists() else None

    assert run_killable(_sleepy, (str(marker),), check, poll=0.2) == STOPPED
    assert time.time() - t0 < 15
    grandchild = int(marker.read_text())
    deadline = time.time() + 3
    while _alive(grandchild) and time.time() < deadline:
        time.sleep(0.1)
    assert not _alive(grandchild)


def test_shutdown_reason_and_normal_exits(tmp_path):
    marker = tmp_path / "pid"
    assert run_killable(_sleepy, (str(marker),), lambda: "shutdown" if marker.exists() else None, poll=0.2) == INTERRUPTED
    assert run_killable(_ok, (), lambda: None, poll=0.1) == DONE
    assert run_killable(_boom, (), lambda: None, poll=0.1) == CRASHED
