"""Get a post ready for review: download the video, transcribe it, grab frames, write the details."""

from __future__ import annotations

import json
import logging
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from yt_dlp import YoutubeDL
from yt_dlp.utils import DownloadError

from .. import db
from ..config import settings
from ..pipeline.common import PipelineError, run_cmd
from ..pipeline.ingest import friendly_error
from ..pipeline.transcribe import transcribe_file
from . import PostStore
from .metadata import write_metadata

log = logging.getLogger("clipper.publish")

YOUTUBE_LINK = re.compile(r"^(https?://)?(www\.|m\.)?(youtube\.com/(watch\?.*v=|shorts/)|youtu\.be/)[\w-]{6,}", re.I)
INSTAGRAM_LINK = re.compile(r"^(https?://)?(www\.|m\.)?instagram\.com/([\w.]+/)?(reel|reels|p|tv)/[\w-]{5,}", re.I)
N_FRAMES = 6


def link_kind(url: str) -> str | None:
    url = url.strip()
    if YOUTUBE_LINK.match(url):
        return "youtube"
    if INSTAGRAM_LINK.match(url):
        return "instagram"
    return None


def normalize_link(url: str) -> str:
    url = url.strip()
    return url if url.startswith("http") else "https://" + url


def _needs_login(msg: str) -> bool:
    low = msg.lower()
    return any(k in low for k in ("login", "log in", "cookies", "rate-limit", "not available", "401", "403",
                                  "empty media response", "private"))


class _QuietLogger:
    """yt-dlp prints errors to stderr even when quiet; we report them ourselves."""

    def debug(self, msg: str) -> None:
        pass

    info = warning = debug

    def error(self, msg: str) -> None:
        log.debug("yt-dlp: %s", msg)


def _ydl_opts(extra: dict[str, Any], with_cookies: bool) -> dict[str, Any]:
    opts: dict[str, Any] = {"quiet": True, "no_warnings": True, "noplaylist": True, "logger": _QuietLogger(), **extra}
    if with_cookies and settings.cookies_browser:
        opts["cookiesfrombrowser"] = (settings.cookies_browser,)
    return opts


def _run_ydl(url: str, extra: dict[str, Any], download: bool) -> dict[str, Any]:
    """Run yt-dlp; for Instagram, retry with the browser's login cookies if it asks for a login."""
    instagram = link_kind(url) == "instagram"
    attempts = [False, True] if instagram and settings.cookies_browser else [False]
    last: Exception | None = None
    for with_cookies in attempts:
        try:
            with YoutubeDL(_ydl_opts(extra, with_cookies)) as ydl:
                info = ydl.extract_info(url, download=download)
                return ydl.sanitize_info(info)
        except DownloadError as e:
            last = e
            if not (instagram and not with_cookies and _needs_login(str(e))):
                break
            log.info("Instagram wants a login; retrying with %s cookies", settings.cookies_browser)
        except Exception as e:  # cookie extraction problems (Keychain denied, browser not installed)
            last = e
            break
    raise PipelineError(link_error(str(last), instagram))


def link_error(msg: str, instagram: bool) -> str:
    low = msg.lower()
    if instagram:
        if "keychain" in low or "decrypt" in low or ("could not find" in low and "cookies" in low):
            return (f"Couldn't read your {settings.cookies_browser} login for Instagram. Open Instagram in "
                    f"{settings.cookies_browser.title()} and log in, then try again (click 'Always Allow' if macOS asks).")
        if _needs_login(msg):
            if not settings.cookies_browser:
                return ("Instagram needs a login for this reel. Set CLIPPER_COOKIES_BROWSER=chrome in .env (and be logged "
                        "in to instagram.com in Chrome), then restart Clipper.")
            return (f"Instagram needs you to be logged in. Log in to instagram.com in {settings.cookies_browser.title()}, "
                    "then try again. Private accounts' reels can't be downloaded.")
    return friendly_error(msg)


def probe_link(url: str) -> dict[str, Any]:
    """Quick metadata check used when a link is pasted."""
    info = _run_ydl(url, {"skip_download": True}, download=False)
    if info.get("_type") == "playlist":
        entries = [e for e in info.get("entries") or [] if e]
        if not entries:
            raise PipelineError("That link has no video in it.")
        info = entries[0]  # Instagram carousels: take the first video
    if info.get("is_live") or info.get("live_status") in ("is_live", "is_upcoming"):
        raise PipelineError("That's a live stream. Paste it on the Clips page to record and clip it live.")
    duration = info.get("duration") or 0
    if duration > 15 * 60:
        raise PipelineError(f"That video is {duration / 60:.0f} minutes long. Posting is meant for Shorts and Reels; "
                            "use the Clips page to cut long videos into clips first.")
    handle = info.get("uploader_id") if str(info.get("uploader_id") or "").startswith("@") else None
    handle = handle or info.get("channel") or info.get("uploader_id") or info.get("uploader")
    title = info.get("title") or ""
    if re.match(r"^(Video|Reel) by ", title):  # Instagram's placeholder title
        title = ""
    return {
        "webpage_url": info.get("webpage_url") or url,
        "title": title,
        "caption": info.get("description") or "",
        "uploader": handle,
        "duration": duration,
        "width": info.get("width"),
        "height": info.get("height"),
        "thumbnail": info.get("thumbnail"),
    }


# ----------------------------------------------------------------- media

def probe_media(path: Path) -> dict[str, Any]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries",
         "stream=codec_type,codec_name,width,height:stream_side_data=rotation:format=duration,format_name",
         "-of", "json", str(path)],
        capture_output=True, text=True, check=True,
    ).stdout
    data = json.loads(out)
    v = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
    a = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), {})
    w, h = int(v.get("width") or 0), int(v.get("height") or 0)
    for sd in v.get("side_data_list", []) or []:
        if abs(int(sd.get("rotation", 0) or 0)) in (90, 270):
            w, h = h, w
    return {"vcodec": v.get("codec_name"), "acodec": a.get("codec_name"), "width": w, "height": h,
            "duration": float(data.get("format", {}).get("duration") or 0)}


def ensure_upload_ready_mp4(src: Path, dst: Path) -> None:
    """H.264 + AAC in MP4: copy when possible, re-encode only what isn't."""
    m = probe_media(src)
    vcodec = ["-c:v", "copy"] if m["vcodec"] == "h264" else \
        ["-c:v", settings.video_encoder, "-b:v", "10M"] if "videotoolbox" in settings.video_encoder else \
        ["-c:v", "libx264", "-crf", "18", "-preset", "fast"]
    acodec = ["-c:a", "copy"] if m["acodec"] == "aac" else ["-c:a", "aac", "-b:a", "192k"]
    tmp = dst.with_suffix(".tmp.mp4")
    run_cmd(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(src),
             "-map", "0:v:0", "-map", "0:a:0?", *vcodec, *acodec, "-movflags", "+faststart", str(tmp)])
    tmp.replace(dst)


def download(post: dict[str, Any], store: PostStore) -> None:
    db.update_post(post["id"], stage="Downloading the video", progress=0.05)
    h = settings.max_download_height

    def hook(d: dict[str, Any]) -> None:
        if d.get("status") == "downloading":
            total = d.get("total_bytes") or d.get("total_bytes_estimate") or 0
            if total:
                db.update_post(post["id"], progress=0.05 + 0.4 * min(d.get("downloaded_bytes", 0) / total, 1.0))

    for old in store.root.glob("source.*"):
        old.unlink()
    _run_ydl(post["source_url"], {
        "format": f"bv*[height<={h}][vcodec^=avc1]+ba[ext=m4a]/bv*[height<={h}]+ba/b[height<={h}]/b",
        "merge_output_format": "mp4",
        "outtmpl": str(store.root / "source.%(ext)s"),
        "progress_hooks": [hook], "noprogress": True, "overwrites": True,
    }, download=True)
    produced = [p for p in store.root.glob("source.*") if not p.name.endswith((".part", ".ytdl"))]
    if not produced:
        raise PipelineError("The download finished but no video file was produced.")
    db.update_post(post["id"], stage="Preparing the video file", progress=0.5)
    ensure_upload_ready_mp4(produced[0], store.video)
    for p in produced:
        p.unlink(missing_ok=True)


def transcribe(post: dict[str, Any], store: PostStore) -> dict[str, Any]:
    if store.transcript_json.exists():
        return store.read_json(store.transcript_json)
    db.update_post(post["id"], stage="Listening to the video", progress=0.6)
    data: dict[str, Any] = {"language": None, "text": ""}
    if probe_media(store.video)["acodec"]:
        with tempfile.TemporaryDirectory() as tmp:
            wav = Path(tmp) / "audio.wav"
            run_cmd(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(store.video),
                     "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)])
            words, lang = transcribe_file(str(wav))
        data = {"language": lang if words else None, "text": " ".join(w["w"] for w in words).strip()}
    store.write_json(store.transcript_json, data)
    return data


def grab_frames(store: PostStore, duration: float) -> list[bytes]:
    frames = []
    for i in range(N_FRAMES):
        t = duration * (i + 0.5) / N_FRAMES
        out = store.frames_dir / f"f{i}.jpg"
        if not out.exists():
            run_cmd(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{t:.2f}", "-i", str(store.video),
                     "-frames:v", "1", "-vf", "scale='min(720,iw)':-2", "-q:v", "4", str(out)])
        if out.exists():
            frames.append(out.read_bytes())
    if not store.thumb.exists():
        run_cmd(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", f"{duration * 0.4:.2f}",
                 "-i", str(store.video), "-frames:v", "1", "-vf", "scale='min(720,iw)':-2", "-q:v", "3", str(store.thumb)])
    return frames


def prepare(post_id: str) -> None:
    post = db.get_post(post_id)
    if post is None:
        return
    store = PostStore(post_id)
    if not store.video.exists():
        if post["source"] != "link":
            raise PipelineError("The clip's video file is missing.")
        download(post, store)
    m = probe_media(store.video)
    db.update_post(post_id, width=m["width"], height=m["height"], duration_s=round(m["duration"], 2))
    tr = transcribe(post, store)
    db.update_post(post_id, language=tr.get("language"))

    frames = grab_frames(store, m["duration"])
    db.update_post(post_id, thumb_path=store.rel(store.thumb), video_path=store.rel(store.video))
    post = db.get_post(post_id) or post
    if not post.get("title"):
        db.update_post(post_id, stage="Writing the title, description and tags", progress=0.8)
        meta = write_metadata(post, tr.get("text") or "", frames)
        db.update_post(post_id, title=meta["title"], description=meta["description"],
                       tags_json=json.dumps(meta["tags"], ensure_ascii=False), category_id=meta["category_id"])
    db.update_post(post_id, status="ready", stage="Ready for review", progress=1.0, error=None)
