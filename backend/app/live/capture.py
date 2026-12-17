"""Records a live stream into ~6 s MPEG-TS segments (a rolling DVR on disk).

YouTube serves live video and audio as separate HLS playlists, so ffmpeg reads both and muxes
them into segments. HLS URLs expire after a few hours and connections drop, so the recorder
re-resolves the stream and restarts ffmpeg whenever it exits, until the stream ends or the
user stops recording.
"""

from __future__ import annotations

import logging
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from yt_dlp import YoutubeDL

from ..config import settings
from .timeline import Timeline

log = logging.getLogger("clipper.live")

SEGMENT_S = 6


def pick_formats(formats: list[dict[str, Any]], max_height: int) -> tuple[dict | None, dict | None]:
    """Choose (video, audio) HLS formats. Audio is None when the video format already has sound."""
    def is_hls(f: dict) -> bool:
        return str(f.get("protocol", "")).startswith("m3u8")

    def has(f: dict, kind: str) -> bool:
        return f.get(kind) not in (None, "none")

    hls = [f for f in formats if is_hls(f) and f.get("url")]
    video_only = [f for f in hls if has(f, "vcodec") and not has(f, "acodec") and (f.get("height") or 0) <= max_height]
    audio_only = [f for f in hls if f.get("vcodec") == "none"]
    muxed = [f for f in hls if has(f, "vcodec") and has(f, "acodec") and (f.get("height") or 0) <= max_height]

    def video_key(f: dict) -> tuple:
        return (str(f.get("vcodec", "")).startswith("avc1"), f.get("height") or 0, f.get("tbr") or 0)

    if video_only and audio_only:
        video = max(video_only, key=video_key)
        audio = max(audio_only, key=lambda f: (f.get("abr") or f.get("tbr") or 0, str(f.get("format_id"))))
        return video, audio
    if muxed:
        return max(muxed, key=video_key), None
    return None, None


def resolve_stream(url: str) -> dict[str, Any]:
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    live = bool(info.get("is_live")) or info.get("live_status") == "is_live"
    out: dict[str, Any] = {"live": live, "live_status": info.get("live_status"),
                           "headers": info.get("http_headers") or {}}
    if live:
        video, audio = pick_formats(info.get("formats") or [], settings.max_download_height)
        out["video"], out["audio"] = video, audio
    return out


def ffmpeg_cmd(stream: dict[str, Any], seg_dir: Path, list_csv: Path, start_number: int, resume: bool = False) -> list[str]:
    ua = stream["headers"].get("User-Agent", "Mozilla/5.0")
    inp = ["-user_agent", ua, "-rw_timeout", "20000000"]  # give up after 20 s without data, then we reconnect
    if resume:
        # ffmpeg normally starts 3 HLS segments behind the live edge; on a reconnect that would
        # re-record seconds we already have, so start at the newest segment instead.
        inp += ["-live_start_index", "-1"]
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]
    cmd += [*inp, "-i", stream["video"]["url"]]
    if stream.get("audio"):
        cmd += [*inp, "-i", stream["audio"]["url"], "-map", "0:v:0", "-map", "1:a:0"]
    else:
        cmd += ["-map", "0:v:0", "-map", "0:a:0?"]
    cmd += [
        "-c", "copy",
        "-f", "segment", "-segment_time", str(SEGMENT_S), "-reset_timestamps", "1",
        "-segment_start_number", str(start_number),
        "-segment_list", str(list_csv), "-segment_list_type", "csv",
        str(seg_dir / "seg_%06d.ts"),
    ]
    return cmd


class Recorder:
    """Runs in its own thread. Sets .ended_reason (or .error) when it stops for good."""

    def __init__(self, url: str, timeline: Timeline, on_status: Callable[[str, str], None]):
        self.url = url
        self.timeline = timeline
        self.on_status = on_status  # (state, message)
        self.stop_event = threading.Event()
        self.done = threading.Event()
        self.ended_reason: str | None = None
        self.error: str | None = None
        self._proc: subprocess.Popen | None = None

    def stop(self) -> None:
        self.stop_event.set()
        proc = self._proc
        if proc and proc.poll() is None:
            proc.terminate()  # ffmpeg finalises the current segment and writes it to the list on SIGTERM

    def run(self) -> None:
        try:
            self._run()
        except Exception as e:  # never let the thread die silently
            log.exception("recorder crashed")
            self.error = f"Recorder crashed: {e}"
        finally:
            self.done.set()

    def _run(self) -> None:
        failures = 0
        max_s = settings.live_max_hours * 3600
        while not self.stop_event.is_set():
            if self.timeline.end >= max_s:
                self.ended_reason = f"Reached the {settings.live_max_hours:g}-hour recording limit."
                return
            try:
                stream = resolve_stream(self.url)
            except Exception as e:
                failures += 1
                log.warning("resolve failed (%d): %s", failures, e)
                if failures >= 6:
                    self.error = f"Could not reach the stream: {e}"
                    return
                self.on_status("reconnecting", "Reconnecting to the stream…")
                self.stop_event.wait(min(5 * failures, 30))
                continue
            if not stream["live"]:
                self.ended_reason = "The stream has ended." if self.timeline.end else "This stream is not live."
                return
            if not stream.get("video"):
                self.error = "Could not find a recordable video format for this stream."
                return

            list_csv = self.timeline.dir / f"run_{int(time.time())}.csv"
            resume = self.timeline.end > 0
            if resume:
                self.timeline.mark_join()
            cmd = ffmpeg_cmd(stream, self.timeline.dir, list_csv, self.timeline.next_number, resume)
            self.on_status("recording", "")
            before = len(self.timeline.segments)
            self._proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
            seen = 0
            while True:
                exited = self._proc.poll() is not None
                seen = self._read_new(list_csv, seen)
                if exited:
                    break
                if self.timeline.end >= max_s:
                    self._proc.terminate()
                time.sleep(0.5)
            stderr = (self._proc.stderr.read() if self._proc.stderr else "")[-500:]
            self._proc = None
            if self.stop_event.is_set():
                return
            if len(self.timeline.segments) == before:
                failures += 1
                log.warning("ffmpeg produced nothing (%d): %s", failures, stderr.strip())
                if failures >= 6:
                    self.error = "The recorder keeps failing to read the stream." + (f" ({stderr.strip()[-200:]})" if stderr.strip() else "")
                    return
                self.stop_event.wait(min(3 * failures, 20))
            else:
                failures = 0
            self.on_status("reconnecting", "Reconnecting to the stream…")

    def _read_new(self, list_csv: Path, seen: int) -> int:
        if not list_csv.exists():
            return seen
        lines = [ln for ln in list_csv.read_text().splitlines() if ln.strip()]
        for ln in lines[seen:]:
            parts = ln.rsplit(",", 2)
            if len(parts) != 3:
                continue
            name, start, end = parts[0], float(parts[1]), float(parts[2])
            if (self.timeline.dir / name).exists() and end > start:
                self.timeline.add(name, end - start)
        return len(lines)
