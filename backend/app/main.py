"""HTTP API.  Run with:  uv run uvicorn app.main:app --reload --port 8765"""

from __future__ import annotations

import json
import re
import shutil
from contextlib import asynccontextmanager
from html import escape
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field, field_validator

from . import db, jobqueue
from .pipeline.common import PipelineError
from .pipeline.ingest import fetch_info
from .config import settings
from .publish import PostStore
from .publish import youtube
from .publish.metadata import CATEGORIES, TAGS_MAX, TITLE_MAX, clean_tags, credit_line, is_short_format, tags_length
from .publish.prepare import link_kind, normalize_link, probe_link
from .publish.schedule import check_time, next_free_slots
from .storage import ProjectStore

YOUTUBE_RE = re.compile(
    r"^(https?://)?(www\.|m\.|music\.)?("
    r"(youtube\.com/(watch\?.*v=|shorts/|live/|embed/)|youtu\.be/)[\w-]{6,}"  # a video or stream
    r"|youtube\.com/(@[\w.-]+|channel/[\w-]+|c/[\w.-]+)/live/?$"            # a channel's current live stream
    r")",
    re.I,
)


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="Clipper API", lifespan=lifespan)
# Serve only project artifacts (not the SQLite DB that also lives in data_dir).
app.mount("/media/projects", StaticFiles(directory=settings.projects_dir), name="media")
app.mount("/media/posts", StaticFiles(directory=settings.posts_dir), name="post_media")


class CreateProject(BaseModel):
    url: str
    max_clips: int = Field(default=settings.default_max_clips, ge=1, le=30)
    # Only use part of the video (seconds into the source video). Either may be omitted.
    start_s: float | None = Field(default=None, ge=0)
    end_s: float | None = Field(default=None, gt=0)

    @field_validator("url")
    @classmethod
    def check_url(cls, v: str) -> str:
        v = v.strip()
        if not YOUTUBE_RE.match(v):
            raise ValueError("Please paste a YouTube video or live stream link (youtube.com/watch?v=... or youtu.be/...).")
        return v if v.startswith("http") else "https://" + v


def _media_url(rel: str | None) -> str | None:
    return f"/media/{rel}" if rel else None


class ClipThat(BaseModel):
    seconds: float = Field(default=60, ge=10, le=180)


class LiveSettings(BaseModel):
    auto_clips: bool


def _live_out(project_id: str) -> dict[str, Any] | None:
    live = db.get_live(project_id)
    if live is None:
        return None
    out = {k: live[k] for k in ("state", "recorded_s", "transcribed_s", "chat_rate", "message",
                                "started_at", "heartbeat_at", "ended_at")}
    out["auto_clips"] = bool(live["auto_clips"])
    out["chat_ok"] = bool(live["chat_ok"])
    out["stop_requested"] = bool(live["stop_requested"])
    out["tail"] = json.loads(live["tail_json"] or "[]")
    out["requests"] = [{k: r[k] for k in ("id", "at_s", "length_s", "status", "error", "created_at")}
                       for r in db.list_clip_requests(project_id)][-10:]
    return out


def _project_out(p: dict[str, Any], with_clips: bool = False) -> dict[str, Any]:
    out = {k: p[k] for k in ("id", "source_url", "kind", "title", "duration_s", "thumbnail", "status",
                             "stage", "progress", "error", "max_clips", "created_at", "updated_at")}
    out["range_start_s"] = p.get("range_start_s")
    out["range_end_s"] = p.get("range_end_s")
    if p.get("kind") == "live":
        out["live"] = _live_out(p["id"])
    if with_clips:
        clips = db.list_clips(p["id"])
        for c in clips:
            c["video_url"] = _media_url(c.pop("video_path"))
            c["srt_url"] = _media_url(c.pop("srt_path"))
            c["thumb_url"] = _media_url(c.pop("thumb_path"))
        out["clips"] = clips
    return out


@app.get("/api/health")
def health() -> dict[str, Any]:
    return {"ok": True, "llm_provider": settings.llm_provider, "llm_model": settings.llm_model,
            "asr_backend": settings.asr_backend}


@app.post("/api/projects", status_code=201)
def create_project(body: CreateProject) -> dict[str, Any]:
    """Check the link right away (bad links fail now, not minutes later), then start the right flow."""
    try:
        info = fetch_info(body.url)
    except PipelineError as e:
        raise HTTPException(422, str(e)) from e
    status = info.get("live_status")
    if status == "is_upcoming":
        raise HTTPException(422, "This stream hasn't started yet. Paste the link again once it is live.")

    if info.get("is_live") or status == "is_live":
        p = db.create_project(info.get("webpage_url") or body.url, body.max_clips, kind="live",
                              title=info.get("title"), thumbnail=info.get("thumbnail"), duration_s=0)
        ProjectStore(p["id"]).write_json(ProjectStore(p["id"]).info_json, info)
        return _project_out(p)

    duration = float(info.get("duration") or 0)
    start, end = _pick_range(body, duration)
    length = (end - start) if end is not None else duration
    limit = settings.max_video_minutes * 60
    if length > limit:
        hint = (" Choose a part of it under \"Only part of the video\" (for example the first "
                f"{fmt_hm(limit)}).") if end is None else ""
        raise HTTPException(422, f"{'That part is' if end is not None else 'This video is'} {fmt_hm(length)} long; "
                                 f"the limit is {fmt_hm(limit)}.{hint}")
    p = db.create_project(body.url, body.max_clips, title=info.get("title"), thumbnail=info.get("thumbnail"),
                          duration_s=length or None, range_start_s=start if end is not None else None,
                          range_end_s=end)
    store = ProjectStore(p["id"])
    if end is not None:
        info["range"] = {"start": start, "end": end}
    store.write_json(store.info_json, info)
    jobqueue.enqueue(p["id"])
    return _project_out(p)


def fmt_hm(seconds: float) -> str:
    h, m = divmod(round(seconds / 60), 60)
    return f"{h} h {m} min" if h and m else f"{h} h" if h else f"{m} min"


def _pick_range(body: CreateProject, duration: float) -> tuple[float, float | None]:
    """Validated (start, end) in source seconds; end None = the whole video."""
    if body.start_s is None and body.end_s is None:
        return 0.0, None
    start = body.start_s or 0.0
    end = body.end_s if body.end_s is not None else duration
    if duration:
        if start >= duration:
            raise HTTPException(422, f"The video is only {fmt_hm(duration)} long, so it can't start there.")
        end = min(end, duration)
    if end - start < 60:
        raise HTTPException(422, "Choose a part that is at least 1 minute long.")
    if start <= 1 and duration and end >= duration - 1:
        return 0.0, None  # that's the whole video
    return start, end


def _require_live(project_id: str) -> dict[str, Any]:
    p = db.get_project(project_id)
    if p is None:
        raise HTTPException(404, "Project not found")
    if p.get("kind") != "live":
        raise HTTPException(400, "This project is not a live stream.")
    return p


@app.post("/api/projects/{project_id}/clip", status_code=201)
def clip_that(project_id: str, body: ClipThat) -> dict[str, Any]:
    """'Clip that!' - clip the last `seconds` of the stream as of right now."""
    p = _require_live(project_id)
    live = db.get_live(project_id)
    if p["status"] != "live" or live is None or live["stop_requested"]:
        raise HTTPException(409, "This stream is no longer being recorded.")
    if live["recorded_s"] < 5:
        raise HTTPException(409, "Recording has only just started. Try again in a few seconds.")
    req = db.add_clip_request(project_id, at_s=live["recorded_s"], length_s=body.seconds)
    return {k: req[k] for k in ("id", "at_s", "length_s", "status", "created_at")}


@app.patch("/api/projects/{project_id}/live")
def update_live_settings(project_id: str, body: LiveSettings) -> dict[str, Any]:
    _require_live(project_id)
    db.update_live(project_id, auto_clips=int(body.auto_clips))
    return _project_out(db.get_project(project_id), with_clips=True)  # type: ignore[arg-type]


@app.post("/api/projects/{project_id}/stop")
def stop_live(project_id: str) -> dict[str, Any]:
    p = _require_live(project_id)
    if p["status"] == "live":
        db.update_live(project_id, stop_requested=1)
        db.update_project(project_id, stage="Stopping…")
    return _project_out(db.get_project(project_id), with_clips=True)  # type: ignore[arg-type]


@app.get("/api/projects")
def list_projects() -> list[dict[str, Any]]:
    return [_project_out(p) for p in db.list_projects()]


@app.get("/api/projects/{project_id}")
def get_project(project_id: str) -> dict[str, Any]:
    p = db.get_project(project_id)
    if p is None:
        raise HTTPException(404, "Project not found")
    return _project_out(p, with_clips=True)


@app.post("/api/projects/{project_id}/retry")
def retry_project(project_id: str, full: bool = False) -> dict[str, Any]:
    """Re-run a project. Cached steps are reused unless full=true, which clears the AI steps."""
    p = db.get_project(project_id)
    if p is None:
        raise HTTPException(404, "Project not found")
    if jobqueue.has_active_job(project_id):
        raise HTTPException(409, "This project is already queued or processing.")
    if p["status"] == "live":
        raise HTTPException(409, "This stream is still being recorded. Stop recording first.")
    if full:
        store = ProjectStore(project_id)
        for path in (store.candidates_json, store.reviewed_json):
            path.unlink(missing_ok=True)
    db.update_project(project_id, status="queued", stage="Waiting in queue", progress=0, error=None,
                      cancel_requested=0)
    jobqueue.enqueue(project_id)
    return _project_out(db.get_project(project_id))  # type: ignore[arg-type]


@app.delete("/api/projects/{project_id}", status_code=204)
def delete_project(project_id: str) -> None:
    p = db.get_project(project_id)
    if p is None:
        raise HTTPException(404, "Project not found")
    if p["status"] == "processing":
        raise HTTPException(409, "Wait for processing to finish before deleting.")
    if p["status"] == "live":
        raise HTTPException(409, "Stop recording before deleting this stream.")
    db.delete_project(project_id)
    ProjectStore(project_id).delete()


# =================================================================== posting to YouTube

class CreatePost(BaseModel):
    url: str

    @field_validator("url")
    @classmethod
    def check_url(cls, v: str) -> str:
        if link_kind(v) is None:
            raise ValueError("Paste an Instagram Reel (instagram.com/reel/...) or a YouTube Short / video link.")
        return normalize_link(v)


class EditPost(BaseModel):
    title: str | None = Field(default=None, max_length=TITLE_MAX)
    description: str | None = Field(default=None, max_length=4900)
    tags: list[str] | None = None
    privacy: Literal["public", "unlisted", "private"] | None = None
    category_id: str | None = None
    add_credit: bool | None = None
    made_for_kids: bool | None = None
    publish_at: float | None = None  # unix time to publish at; send null to publish right away


class ConnectYouTube(BaseModel):
    return_to: str = "http://localhost:3000/publish"


EDITABLE = ("ready", "failed", "stopped")
BUSY = ("queued", "preparing", "upload_queued", "uploading")


def _post_out(p: dict[str, Any]) -> dict[str, Any]:
    out = {k: p[k] for k in ("id", "source", "source_url", "project_id", "clip_id", "status", "stage", "progress",
                             "error", "duration_s", "width", "height", "orig_title", "uploader", "language",
                             "title", "description", "category_id", "privacy", "youtube_id", "youtube_url",
                             "actual_privacy", "publish_at", "created_at", "updated_at")}
    out["tags"] = json.loads(p.get("tags_json") or "[]")
    out["add_credit"] = bool(p["add_credit"])
    out["made_for_kids"] = bool(p["made_for_kids"])
    out["video_url"] = _media_url(p.get("video_path"))
    out["thumb_url"] = _media_url(p.get("thumb_path"))
    out["credit_preview"] = credit_line(p)
    warnings = []
    if p.get("width") and p.get("height") and p["width"] > p["height"]:
        warnings.append("This video is landscape, so YouTube will post it as a normal video, not a Short.")
    if (p.get("duration_s") or 0) > 180:
        warnings.append("This video is longer than 3 minutes, so YouTube will post it as a normal video, not a Short.")
    if p.get("source_url") and not p.get("youtube_id"):
        dup = db.find_uploaded(p["source_url"], p["id"])
        if dup:
            warnings.append(f"You already uploaded this link: {dup['youtube_url']}")
    out["warnings"] = warnings
    out["is_short"] = is_short_format(p)
    return out


def _get_post(post_id: str) -> dict[str, Any]:
    p = db.get_post(post_id)
    if p is None:
        raise HTTPException(404, "Post not found")
    return p


@app.get("/api/posts/slots")
def post_slots(exclude: str | None = None) -> dict[str, Any]:
    """Next free daily posting times (CLIPPER_SCHEDULE_TIMES) not already taken by a scheduled post."""
    return {"slots": next_free_slots(db.scheduled_times(exclude_id=exclude), count=3),
            "times": settings.schedule_times}


@app.get("/api/posts/categories")
def post_categories() -> dict[str, str]:
    return CATEGORIES


@app.post("/api/posts", status_code=201)
def create_post(body: CreatePost) -> dict[str, Any]:
    """Check the link now (bad or private links fail right away), then queue download + AI details."""
    try:
        info = probe_link(body.url)
    except PipelineError as e:
        raise HTTPException(422, str(e)) from e
    p = db.create_post("link", source_url=info["webpage_url"], orig_title=info["title"],
                       orig_caption=info["caption"], uploader=info["uploader"], duration_s=info["duration"] or None,
                       width=info["width"], height=info["height"], add_credit=1, stage="Waiting to download")
    store = PostStore(p["id"])
    store.write_json(store.info_json, info)
    return _post_out(p)


@app.post("/api/clips/{clip_id}/post", status_code=201)
def create_post_from_clip(clip_id: str) -> dict[str, Any]:
    clip = db.get_clip(clip_id)
    if clip is None:
        raise HTTPException(404, "Clip not found")
    for existing in db.list_posts():  # one draft per clip: reopen it instead of making another
        if existing.get("clip_id") == clip_id and not existing.get("youtube_id"):
            return _post_out(existing)
    project = db.get_project(clip["project_id"]) or {}
    pstore = ProjectStore(clip["project_id"])
    src = settings.data_dir / (clip.get("video_path") or "")
    if not clip.get("video_path") or not src.exists():
        raise HTTPException(409, "This clip's video file is missing.")
    info = pstore.read_json(pstore.info_json) if pstore.info_json.exists() else {}
    language = None
    for tj in (pstore.transcript_json, pstore.live_transcript_json):
        if tj.exists():
            language = pstore.read_json(tj).get("language")
            break
    handle = info.get("uploader_id") if str(info.get("uploader_id") or "").startswith("@") else None
    p = db.create_post("clip", source_url=project.get("source_url"), project_id=clip["project_id"], clip_id=clip_id,
                       orig_title=clip.get("title"),
                       orig_caption="\n".join(x for x in (clip.get("hook"), f"From: {project.get('title') or ''}") if x),
                       uploader=handle or info.get("channel") or info.get("uploader"), language=language,
                       add_credit=0, stage="Waiting to start")
    store = PostStore(p["id"])
    shutil.copyfile(src, store.video)
    if clip.get("thumb_path") and (settings.data_dir / clip["thumb_path"]).exists():
        shutil.copyfile(settings.data_dir / clip["thumb_path"], store.thumb)
    store.write_json(store.transcript_json, {"language": language, "text": clip.get("transcript") or ""})
    db.update_post(p["id"], video_path=store.rel(store.video))
    return _post_out(db.get_post(p["id"]))  # type: ignore[arg-type]


@app.get("/api/posts")
def list_posts() -> list[dict[str, Any]]:
    return [_post_out(p) for p in db.list_posts()]


@app.get("/api/posts/{post_id}")
def get_post(post_id: str) -> dict[str, Any]:
    return _post_out(_get_post(post_id))


@app.patch("/api/posts/{post_id}")
def edit_post(post_id: str, body: EditPost) -> dict[str, Any]:
    p = _get_post(post_id)
    if p["status"] not in EDITABLE:
        raise HTTPException(409, "This post can't be edited now." if p["status"] in BUSY
                            else "This video is already on YouTube; edit it in YouTube Studio.")
    fields: dict[str, Any] = {}
    if body.title is not None:
        title = re.sub(r"\s+", " ", body.title.replace("<", "").replace(">", "")).strip()
        if not title:
            raise HTTPException(422, "The title can't be empty.")
        fields["title"] = title
    if body.description is not None:
        fields["description"] = body.description.replace("<", "").replace(">", "")
    if body.tags is not None:
        tags = clean_tags(body.tags)
        if tags_length([t.strip() for t in body.tags if t.strip()]) > TAGS_MAX:
            raise HTTPException(422, f"Tags are too long: YouTube allows {TAGS_MAX} characters in total.")
        fields["tags_json"] = json.dumps(tags, ensure_ascii=False)
    if body.privacy is not None:
        fields["privacy"] = body.privacy
    if body.category_id is not None:
        if body.category_id not in CATEGORIES:
            raise HTTPException(422, "Unknown category.")
        fields["category_id"] = body.category_id
    if body.add_credit is not None:
        fields["add_credit"] = int(body.add_credit)
    if body.made_for_kids is not None:
        fields["made_for_kids"] = int(body.made_for_kids)
    if "publish_at" in body.model_fields_set:
        if body.publish_at is not None and (problem := check_time(body.publish_at)):
            raise HTTPException(422, problem)
        fields["publish_at"] = body.publish_at
    if fields:
        db.update_post(post_id, **fields)
    return _post_out(_get_post(post_id))


@app.post("/api/posts/{post_id}/regenerate")
def regenerate_post(post_id: str) -> dict[str, Any]:
    """Have the AI write the title, description and tags again (the video is not downloaded again)."""
    p = _get_post(post_id)
    if p["status"] not in EDITABLE:
        raise HTTPException(409, "This post can't be changed now.")
    db.update_post(post_id, status="queued", stage="Waiting for the AI", progress=0, error=None, title=None,
                   cancel_requested=0)
    return _post_out(_get_post(post_id))


@app.post("/api/posts/{post_id}/upload")
def upload_post(post_id: str) -> dict[str, Any]:
    p = _get_post(post_id)
    if p["status"] != "ready" or not p.get("title"):
        raise HTTPException(409, "This post isn't ready to upload.")
    if p.get("publish_at") and (problem := check_time(p["publish_at"])):
        raise HTTPException(422, problem)
    st = youtube.status()
    if not st["connected"]:
        raise HTTPException(409, st.get("message") or "Connect your YouTube channel first.")
    db.update_post(post_id, status="upload_queued", stage="Waiting to upload", progress=0, error=None,
                   cancel_requested=0)
    return _post_out(_get_post(post_id))


@app.delete("/api/posts/{post_id}", status_code=204)
def delete_post(post_id: str) -> None:
    p = _get_post(post_id)
    if p["status"] in ("preparing", "uploading"):
        raise HTTPException(409, "Wait for this step to finish before deleting.")
    db.delete_post(post_id)
    PostStore(post_id).delete()


@app.get("/api/youtube/status")
def youtube_status() -> dict[str, Any]:
    return youtube.status()


def _local_url(url: str) -> bool:
    u = urlparse(url)
    return u.scheme in ("http", "https") and u.hostname in ("localhost", "127.0.0.1", "::1")


@app.post("/api/youtube/connect")
def youtube_connect(body: ConnectYouTube, request: Request) -> dict[str, str]:
    """Returns the Google sign-in URL. Google sends the browser back to this API server directly."""
    if not _local_url(body.return_to):
        raise HTTPException(422, "Invalid return address.")
    port = (request.scope.get("server") or ("127.0.0.1", 8765))[1]  # the port this API server listens on
    redirect_uri = f"http://127.0.0.1:{port}/api/youtube/callback"
    try:
        return {"url": youtube.start_connect(redirect_uri, body.return_to)}
    except PipelineError as e:
        raise HTTPException(409, str(e)) from e


@app.get("/api/youtube/callback", response_model=None)
def youtube_callback(state: str = "", code: str = "", error: str = "") -> RedirectResponse | HTMLResponse:
    if error or not code:
        msg = "You cancelled the YouTube sign-in." if error == "access_denied" else f"Sign-in failed: {error or 'no code'}"
        return HTMLResponse(f"<p style='font-family:sans-serif'>{escape(msg)} You can close this tab and try again.</p>", 400)
    try:
        back = youtube.finish_connect(state, code)
    except Exception as e:
        return HTMLResponse(f"<p style='font-family:sans-serif'>Couldn't connect YouTube: {escape(str(e))}</p>", 400)
    sep = "&" if "?" in back else "?"
    return RedirectResponse(f"{back}{sep}youtube=connected", 303)


@app.post("/api/youtube/disconnect")
def youtube_disconnect() -> dict[str, Any]:
    youtube.disconnect()
    return youtube.status()


# =================================================================== stopping things

def _stop_project(project_id: str) -> str:
    outcome = db.cancel_project(project_id)
    if outcome == "live":
        db.update_live(project_id, stop_requested=1)
        db.update_project(project_id, stage="Stopping…")
    return outcome


@app.post("/api/projects/{project_id}/cancel")
def cancel_project(project_id: str) -> dict[str, Any]:
    """Stop whatever this project is doing (processing, waiting in the queue, or recording live)."""
    if db.get_project(project_id) is None:
        raise HTTPException(404, "Project not found")
    _stop_project(project_id)
    return _project_out(db.get_project(project_id), with_clips=True)  # type: ignore[arg-type]


@app.post("/api/posts/{post_id}/cancel")
def cancel_post(post_id: str) -> dict[str, Any]:
    p = _get_post(post_id)
    if p["status"] == "scheduled":
        raise HTTPException(409, "This video is already on YouTube waiting for its time. Change or cancel it in "
                                 "YouTube Studio.")
    db.cancel_post(post_id)
    return _post_out(_get_post(post_id))


def _activity() -> list[dict[str, Any]]:
    items = []
    act = db.active_items()
    for p in act["projects"]:
        items.append({"kind": "live" if p["status"] == "live" else "project", "id": p["id"],
                      "title": p.get("title") or p["source_url"], "status": p["status"], "stage": p.get("stage"),
                      "progress": p.get("progress") or 0, "stopping": bool(p.get("cancel_requested")),
                      "href": f"/projects/{p['id']}"})
    for p in act["posts"]:
        items.append({"kind": "post", "id": p["id"], "title": p.get("title") or p.get("orig_title") or p.get("source_url"),
                      "status": p["status"], "stage": p.get("stage"), "progress": p.get("progress") or 0,
                      "stopping": bool(p.get("cancel_requested")), "href": f"/publish/{p['id']}"})
    return items


@app.get("/api/activity")
def activity() -> list[dict[str, Any]]:
    """Everything that is running or waiting to run right now."""
    return _activity()


@app.post("/api/activity/stop-all")
def stop_all() -> list[dict[str, Any]]:
    act = db.active_items()
    for p in act["projects"]:
        _stop_project(p["id"])
    for p in act["posts"]:
        db.cancel_post(p["id"])
    return _activity()
