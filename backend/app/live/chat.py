"""Live chat velocity: the strongest "something just happened" signal on a live stream.

yt-dlp streams YouTube live chat into a JSON-lines file as it arrives; we tail that file,
take each message's wall-clock timestamp and map it onto the stream clock.
"""

from __future__ import annotations

import json
import logging
import re
import statistics
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from ..pipeline.common import fmt_ts
from .timeline import Timeline

log = logging.getLogger("clipper.live")

REACTION_S = 5.0  # people type a few seconds after the moment they react to
YOUTUBE = re.compile(r"(youtube\.com|youtu\.be)/", re.I)


def message_times(line: str) -> list[float]:
    """Wall-clock times (seconds) of the chat messages in one yt-dlp live_chat JSON line."""
    try:
        data = json.loads(line)
    except json.JSONDecodeError:
        return []
    out = []
    for action in data.get("replayChatItemAction", {}).get("actions", []):
        item = action.get("addChatItemAction", {}).get("item", {})
        for kind, renderer in item.items():
            if kind == "liveChatPlaceholderItemRenderer" or not isinstance(renderer, dict):
                continue
            ts = renderer.get("timestampUsec")
            if ts:
                out.append(int(ts) / 1e6)
    return out


def chat_spikes(times: list[float], t0: float, t1: float, bin_s: float = 10.0,
                history_s: float = 900.0) -> list[tuple[float, int, float]]:
    """Bins in [t0, t1) where chat is much busier than usual: (bin start, count, typical count)."""
    lo = max(0.0, t1 - history_s)
    n_bins = int((t1 - lo) // bin_s)
    if n_bins <= 0:
        return []
    counts = [0] * n_bins
    for t in times:
        if lo <= t < lo + n_bins * bin_s:
            counts[int((t - lo) // bin_s)] += 1
    typical = max(1.0, statistics.median(counts))
    out = []
    for i, c in enumerate(counts):
        start = lo + i * bin_s
        if start >= t0 and c >= max(5, 2.5 * typical):
            out.append((start, c, typical))
    return out


def loud_moments(energy: list[list[float]], t0: float, t1: float) -> list[float]:
    """Seconds in [t0, t1) that are much louder than usual (shouting, laughter, applause)."""
    window = [db for s, db in energy if t0 - 600 <= s < t1 and db > -60]
    if len(window) < 30:
        return []
    typical = statistics.median(window)
    moments: list[float] = []
    for s, db in energy:
        if t0 <= s < t1 and db >= max(typical + 8, -30):
            if not moments or s - moments[-1] > 5:
                moments.append(float(s))
    return moments[:8]


def signal_hints(chat_times: list[float], energy: list[list[float]], t0: float, t1: float) -> str:
    parts = [f"chat burst at {fmt_ts(s)} ({c} messages in 10 s, usually {typ:.0f})"
             for s, c, typ in chat_spikes(chat_times, t0, t1)[:6]]
    parts += [f"loud moment at {fmt_ts(s)}" for s in loud_moments(energy, t0, t1)]
    if not parts:
        return ""
    return ("\nLIVE SIGNALS (hints only - the transcript decides; times match the [S...] timestamps):\n- "
            + "\n- ".join(parts) + "\n")


class ChatWatcher:
    def __init__(self, url: str, live_dir: Path, timeline: Timeline):
        self.url = url
        self.dir = live_dir
        self.timeline = timeline
        self.times: list[float] = []  # stream times of messages
        self.ok = False
        self.stop_event = threading.Event()
        self._proc: subprocess.Popen | None = None
        self._started_wall = time.time()

    def rate_per_min(self) -> float | None:
        if not self.ok:
            return None
        now = self.timeline.end
        return float(sum(1 for t in self.times if now - 60 <= t <= now))

    def stop(self) -> None:
        self.stop_event.set()
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()

    def run(self) -> None:
        if not YOUTUBE.search(self.url):
            return
        try:
            self._run()
        except Exception:
            log.exception("chat watcher crashed (clipping continues without chat)")
        finally:
            self.ok = False

    def _run(self) -> None:
        for old in self.dir.glob("chat.live_chat.json*"):
            old.unlink(missing_ok=True)
        cmd = [sys.executable, "-m", "yt_dlp", "--quiet", "--no-warnings", "--skip-download",
               "--write-subs", "--sub-langs", "live_chat", "-o", str(self.dir / "chat.%(ext)s"), self.url]
        self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pos, buf = 0, ""
        while not self.stop_event.is_set():
            files = sorted(self.dir.glob("chat.live_chat.json*"), key=lambda p: len(p.name))
            path = files[0] if files else None  # the main file, not "-FragN" pieces
            if path and path.exists():
                with path.open("r", encoding="utf-8", errors="replace") as f:
                    f.seek(pos)
                    buf += f.read()
                    pos = f.tell()
                self.ok = True
                *lines, buf = buf.split("\n")
                for line in lines:
                    for wall in message_times(line):
                        if wall < self._started_wall - 2:
                            continue  # backlog from before we joined
                        t = self.timeline.wall_to_stream(wall)
                        if t is not None:
                            self.times.append(max(0.0, t - REACTION_S))
            if self._proc.poll() is not None:
                break  # chat ended or yt-dlp failed; clipping continues without chat
            self.stop_event.wait(2.0)
