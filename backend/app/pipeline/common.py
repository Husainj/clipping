from __future__ import annotations

import subprocess
from typing import Callable, Protocol


class ProgressFn(Protocol):
    def __call__(self, stage: str, fraction: float) -> None: ...


class PipelineError(Exception):
    """An expected failure with a message that is safe to show the user."""


def run_cmd(args: list[str], cwd: str | None = None) -> None:
    proc = subprocess.run(args, cwd=cwd, capture_output=True, text=True)
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip().splitlines()[-15:]
        raise RuntimeError(f"Command failed ({args[0]}): " + "\n".join(tail))


def fmt_ts(seconds: float) -> str:
    m, s = divmod(max(seconds, 0.0), 60)
    h, m = divmod(int(m), 60)
    return f"{h}:{m:02d}:{s:04.1f}" if h else f"{m:02d}:{s:04.1f}"


Noop: Callable[[str, float], None] = lambda stage, fraction: None
