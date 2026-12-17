"""The recorded stream as a list of ~10 s MPEG-TS segments laid end to end.

"Stream time" in the live code means seconds since recording started, counted only over what
was actually captured (if the recorder reconnects, the gap is simply skipped). Everything -
transcript words, clip requests, rendered clips - uses this one clock.
"""

from __future__ import annotations

import json
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from ..pipeline.common import run_cmd


@dataclass
class Segment:
    name: str
    start: float
    end: float


class Timeline:
    def __init__(self, seg_dir: Path):
        self.dir = seg_dir
        self.index_path = seg_dir / "index.json"
        self._lock = threading.Lock()
        self.segments: list[Segment] = []
        self.joins: list[float] = []  # stream times where the recorder reconnected (content may repeat)
        # (wall clock, stream time) samples, used to place chat messages on the stream clock
        self.clock: list[tuple[float, float]] = []
        if self.index_path.exists():
            data = json.loads(self.index_path.read_text())
            self.segments = [Segment(**s) for s in data.get("segments", [])]
            self.joins = data.get("joins", [])

    @property
    def end(self) -> float:
        return self.segments[-1].end if self.segments else 0.0

    @property
    def next_number(self) -> int:
        return len(self.segments)

    def add(self, name: str, duration: float, wall: float | None = None) -> Segment:
        with self._lock:
            seg = Segment(name, round(self.end, 3), round(self.end + max(duration, 0.0), 3))
            self.segments.append(seg)
            self.clock.append((wall or time.time(), seg.end))
            self.clock = self.clock[-500:]
            self._save()
            return seg

    def mark_join(self) -> None:
        """A new recorder run starts here; the first seconds may repeat what was already captured."""
        with self._lock:
            if self.end > 0 and (not self.joins or self.joins[-1] != self.end):
                self.joins.append(self.end)
                self._save()

    def _save(self) -> None:
        tmp = self.index_path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"segments": [asdict(s) for s in self.segments], "joins": self.joins}))
        tmp.replace(self.index_path)

    def covering(self, t0: float, t1: float) -> list[Segment]:
        with self._lock:
            return [s for s in self.segments if s.end > t0 and s.start < t1]

    def wall_to_stream(self, wall: float) -> float | None:
        """Map a wall-clock time to stream time (None if we have no samples yet)."""
        pts = self.clock
        if not pts:
            return None
        if wall <= pts[0][0]:
            return max(0.0, pts[0][1] - (pts[0][0] - wall))
        for (w0, s0), (w1, s1) in zip(pts, pts[1:]):
            if w0 <= wall <= w1:
                return s0 + (s1 - s0) * ((wall - w0) / (w1 - w0) if w1 > w0 else 0)
        return pts[-1][1] + (wall - pts[-1][0])

    # ----------------------------------------------------------- media access

    def _concat_list(self, segs: list[Segment], path: Path) -> Path:
        lines = ["ffconcat version 1.0"] + [f"file '{(self.dir / s.name).as_posix()}'" for s in segs]
        path.write_text("\n".join(lines) + "\n")
        return path

    def extract_audio(self, t0: float, t1: float, out: Path) -> None:
        """Write [t0, t1) of the stream as 16 kHz mono WAV (sample-accurate)."""
        segs = self.covering(t0, t1)
        if not segs:
            raise ValueError(f"No recorded segments cover {t0:.1f}-{t1:.1f}s")
        lst = self._concat_list(segs, out.with_suffix(".ffconcat"))
        run_cmd([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
            "-ss", f"{t0 - segs[0].start:.3f}", "-t", f"{t1 - t0:.3f}",
            "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(out),
        ])
        lst.unlink(missing_ok=True)

    def extract_video(self, t0: float, t1: float, out: Path) -> float:
        """Stream-copy the whole segments covering [t0, t1) into one MP4.

        Returns the stream time at which the file starts, so callers can convert times.
        """
        segs = self.covering(t0, t1)
        if not segs:
            raise ValueError(f"No recorded segments cover {t0:.1f}-{t1:.1f}s")
        lst = self._concat_list(segs, out.with_suffix(".ffconcat"))
        run_cmd([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
            "-c", "copy", "-movflags", "+faststart", str(out),
        ])
        lst.unlink(missing_ok=True)
        return segs[0].start

    def join_all(self, out: Path) -> None:
        """Stream-copy the entire recording into one MP4 (used after the stream ends)."""
        with self._lock:
            segs = list(self.segments)
        lst = self._concat_list(segs, out.with_suffix(".ffconcat"))
        run_cmd([
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-f", "concat", "-safe", "0", "-i", str(lst),
            "-c", "copy", "-movflags", "+faststart", str(out),
        ])
        lst.unlink(missing_ok=True)
