"""Step 1-2: fetch metadata and download the source video + a 16 kHz mono WAV for ASR."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from ..config import settings
from ..storage import ProjectStore
from .common import PipelineError, ProgressFn, run_cmd

KEEP_FIELDS = (
    "id", "title", "description", "duration", "thumbnail", "uploader", "channel",
    "upload_date", "live_status", "is_live", "heatmap", "chapters", "webpage_url",
    "width", "height", "language",
)


def friendly_error(msg: str) -> str:
    low = msg.lower()
    if "confirm your age" in low or "age-restricted" in low:
        return "This video is age-restricted. YouTube requires signing in to download it, which isn't supported yet."
    if "private video" in low:
        return "This video is private."
    if "members-only" in low or "join this channel" in low:
        return "This video is for channel members only."
    if "not currently live" in low or "no live stream" in low:
        return "This channel is not live right now."
    if "video unavailable" in low:
        return "This video is unavailable."
    return f"Could not read this video: {msg.replace('ERROR: ', '').strip()[:300]}"


def fetch_info(url: str) -> dict[str, Any]:
    opts = {"quiet": True, "no_warnings": True, "skip_download": True, "noplaylist": True}
    try:
        with YoutubeDL(opts) as ydl:
            info = ydl.sanitize_info(ydl.extract_info(url, download=False))
    except DownloadError as e:
        raise PipelineError(friendly_error(str(e))) from e
    if info.get("_type") == "playlist":
        raise PipelineError("Playlists are not supported - paste a single video link.")
    return {k: info.get(k) for k in KEEP_FIELDS}


def ingest(url: str, store: ProjectStore, progress: ProgressFn) -> dict[str, Any]:
    if store.info_json.exists() and store.video.exists() and store.audio.exists():
        return store.read_json(store.info_json)

    progress("Reading video info", 0.0)
    # The API already fetched the metadata when the project was created; reuse it.
    info = store.read_json(store.info_json) if store.info_json.exists() else fetch_info(url)

    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise PipelineError("This is a live stream. Paste the link again on the home page to record and clip it live.")
    duration = info.get("duration") or 0
    if duration <= 0:
        raise PipelineError("Could not determine the video duration.")
    rng = info.get("range")
    part = (rng["end"] - rng["start"]) if rng else duration
    if part > settings.max_video_minutes * 60:
        raise PipelineError(
            f"Video is {part / 60:.0f} min long; the limit is {settings.max_video_minutes} min."
        )
    store.write_json(store.info_json, info)

    h = settings.max_download_height
    label = (f"Downloading video (the whole video downloads fastest; only {fmt_clock(rng['start'])}–"
             f"{fmt_clock(rng['end'])} will be used)") if rng else "Downloading video"

    def hook(d: dict[str, Any]) -> None:
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                progress(label, min(d.get("downloaded_bytes", 0) / total, 1.0))

    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        # Prefer H.264 (fast hardware decode/encode on Mac), fall back to anything <= h.
        "format": (
            f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/"
            f"bv*[height<={h}]+ba/b[height<={h}]/b"
        ),
        "merge_output_format": "mp4",
        "outtmpl": str(store.root / ("full.%(ext)s" if rng else "source.%(ext)s")),
        "progress_hooks": [hook],
        "noprogress": True,
        "overwrites": True,
    }
    progress(label, 0.0)
    try:
        with YoutubeDL(opts) as ydl:
            ydl.download([url])
    except DownloadError as e:
        raise PipelineError(f"Download failed: {e}") from e

    if rng:
        full = next((f for f in sorted(store.root.glob("full.*")) if not f.name.endswith((".part", ".ytdl"))), None)
        if full is None:
            raise PipelineError("Download finished but no video file was produced.")
        progress(f"Cutting out {fmt_clock(rng['start'])}–{fmt_clock(rng['end'])}", 1.0)
        info = cut_range(full, store.video, info)
        store.write_json(store.info_json, info)
        for f in store.root.glob("full.*"):
            f.unlink(missing_ok=True)  # the rest of the video isn't needed any more

    if not store.video.exists():
        # yt-dlp may have produced another container; normalise to mp4.
        produced = sorted(store.root.glob("source.*"))
        if not produced:
            raise PipelineError("Download finished but no video file was produced.")
        run_cmd(["ffmpeg", "-y", "-i", str(produced[0]), "-c", "copy", str(store.video)])

    progress("Extracting audio", 1.0)
    rng = info.get("range")
    # For a part of a video, stop the audio exactly at the chosen end (the cut file can run a little longer),
    # so no transcript words - and therefore no clips - come from after it.
    limit = ["-t", f"{float(rng['end']) - float(rng['start']):.3f}"] if rng else []
    run_cmd([
        "ffmpeg", "-y", "-i", str(store.video), *limit, "-vn", "-ac", "1", "-ar", "16000",
        "-c:a", "pcm_s16le", str(store.audio),
    ])
    return info


# ------------------------------------------------------------- part of a video

def fmt_clock(seconds: float) -> str:
    s = int(round(seconds))
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def keyframe_at_or_before(video: Path, t: float) -> float:
    """Time of the last video keyframe at or before t (stream-copy cuts can only start on one)."""
    if t <= 0:
        return 0.0
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-skip_frame", "nokey",
         "-read_intervals", f"{max(0.0, t - 15):.3f}%{t + 0.5:.3f}", "-show_entries", "frame=pts_time",
         "-of", "csv=p=0", str(video)],
        capture_output=True, text=True,
    ).stdout
    times = []
    for tok in out.replace(",", " ").split():  # ffprobe sometimes adds a trailing comma
        try:
            times.append(float(tok))
        except ValueError:
            continue
    before = [x for x in times if x <= t + 0.01]
    return max(before) if before else max(0.0, t - 15)


def shift_range_info(info: dict[str, Any], start: float, end: float) -> dict[str, Any]:
    """Make info.json describe just [start, end): heatmap/chapters shifted to start at 0."""
    out = dict(info)
    out["source_duration"] = info.get("source_duration") or info.get("duration")
    out["duration"] = round(end - start, 3)
    out["range"] = {**(info.get("range") or {}), "start": round(start, 3), "end": round(end, 3)}

    def shift(items: list[dict[str, Any]] | None) -> list[dict[str, Any]] | None:
        if not items:
            return items
        kept = []
        for it in items:
            s0, s1 = float(it.get("start_time", 0)), float(it.get("end_time", 0))
            if s1 <= start or s0 >= end:
                continue
            kept.append({**it, "start_time": max(0.0, s0 - start), "end_time": min(end, s1) - start})
        return kept

    out["heatmap"] = shift(info.get("heatmap"))
    out["chapters"] = shift(info.get("chapters"))
    return out


def cut_range(full: Path, dest: Path, info: dict[str, Any]) -> dict[str, Any]:
    """Stream-copy the chosen part out of the full download (no re-encode, takes seconds)."""
    rng = info["range"]
    start = keyframe_at_or_before(full, float(rng["start"]))
    end = float(rng["end"])
    run_cmd(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{start:.3f}", "-i", str(full),
             "-t", f"{end - start:.3f}", "-map", "0:v:0", "-map", "0:a:0?", "-c", "copy",
             "-avoid_negative_ts", "make_zero", "-movflags", "+faststart", str(dest)])
    out = shift_range_info(info, start, end)
    # Stream copy can run a few seconds past `end` (it stops on a keyframe): record the real length.
    probed = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                             str(dest)], capture_output=True, text=True).stdout.strip()
    try:
        out["duration"] = round(float(probed), 3)
    except ValueError:
        pass
    return out
