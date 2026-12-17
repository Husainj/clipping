"""Publisher job bodies. The prepare and upload steps run inside a stoppable child process
(app/killable.py), so they live in a normal module the child can import."""

from __future__ import annotations

import json
import logging
import time
import traceback
from datetime import datetime

from .. import db
from ..pipeline.common import PipelineError
from ..pipeline.llm import LLMError
from . import PostStore
from .metadata import final_description, is_short_format
from .prepare import prepare
from .youtube import AUDIT_FORM_URL, NeedsReconnect, check_status, upload

log = logging.getLogger("clipper.publish")

REJECTIONS = {
    "duplicate": "YouTube rejected it as a duplicate of a video already on your channel.",
    "copyright": "YouTube rejected it for copyright.",
    "claim": "YouTube rejected it because of a copyright claim.",
    "termsOfUse": "YouTube rejected it for breaking its terms of use.",
    "inappropriate": "YouTube rejected it as inappropriate.",
    "length": "YouTube rejected it: the video is too long.",
    "uploaderAccountSuspended": "YouTube rejected it: the channel is suspended.",
}


def do_prepare(post: dict) -> None:
    log.info("[post %s] preparing %s", post["id"], post.get("source_url") or post.get("clip_id"))
    try:
        prepare(post["id"])
        log.info("[post %s] ready for review", post["id"])
    except PipelineError as e:
        log.warning("[post %s] failed: %s", post["id"], e)
        db.update_post(post["id"], status="failed", stage="Failed", error=str(e))
    except LLMError as e:
        log.warning("[post %s] AI step failed: %s", post["id"], e)
        db.update_post(post["id"], status="failed", stage="Failed",
                       error=f"The AI couldn't write the details: {e}"[:500] + " Press Try again.")
    except Exception as e:
        log.error("[post %s] crashed:\n%s", post["id"], traceback.format_exc())
        db.update_post(post["id"], status="failed", stage="Failed", error=f"Internal error: {e}"[:500])


UPLOAD_LEAD_S = 5 * 60  # the editor asks for 15+ minutes; at upload time 5 is still enough

LOCKED_MSG = ("YouTube kept this video Private. Google does this for uploads from API projects that haven't "
              f"passed YouTube's free API audit. Apply here: {AUDIT_FORM_URL} . You can still see the video "
              "in YouTube Studio.")


def _local(ts: float) -> str:
    return datetime.fromtimestamp(ts).strftime("%a %d %b, %I:%M %p").replace(" 0", " ")


def do_upload(post: dict) -> None:
    pid = post["id"]
    publish_at = post.get("publish_at")
    if publish_at and publish_at < time.time() + UPLOAD_LEAD_S:  # waited in the queue too long
        db.update_post(pid, status="ready", stage="Pick a new time",
                       error="The scheduled time is too close or has passed. Pick a new time, then press Schedule again.")
        return
    log.info("[post %s] uploading %r as %s", pid, post["title"],
             f"scheduled for {_local(publish_at)}" if publish_at else post["privacy"])
    db.update_post(pid, stage="Uploading to YouTube", progress=0.0)
    snippet = {
        "title": post["title"],
        "description": final_description(post),
        "tags": json.loads(post.get("tags_json") or "[]"),
        "categoryId": post.get("category_id") or "24",
    }
    if post.get("language"):
        snippet["defaultAudioLanguage"] = post["language"]

    last = {"p": -1.0}

    def on_progress(p: float) -> None:
        if p - last["p"] >= 0.02 or p >= 1.0:
            last["p"] = p
            db.update_post(pid, progress=round(p, 3), stage=f"Uploading to YouTube ({p * 100:.0f}%)")

    try:
        r = upload(PostStore(pid).video, snippet, post["privacy"], bool(post.get("made_for_kids")), on_progress,
                   publish_at=publish_at)
    except PipelineError as e:
        log.warning("[post %s] upload failed: %s", pid, e)
        db.update_post(pid, status="ready", stage="Upload failed", error=str(e))
        return
    except Exception as e:
        log.error("[post %s] upload crashed:\n%s", pid, traceback.format_exc())
        db.update_post(pid, status="ready", stage="Upload failed", error=f"Upload failed: {e}"[:500])
        return

    url = r["url"] if is_short_format(post) else f"https://www.youtube.com/watch?v={r['id']}"
    fields = {"youtube_id": r["id"], "youtube_url": url, "actual_privacy": r["privacy"], "progress": 1.0}
    if r.get("upload_status") == "rejected":
        reason = REJECTIONS.get(r.get("rejection") or "", f"YouTube rejected the video ({r.get('rejection')}).")
        db.update_post(pid, status="failed", stage="Rejected by YouTube", error=reason, **fields)
    elif publish_at:
        if r.get("publish_at"):
            db.update_post(pid, status="scheduled", stage=f"Scheduled: goes public {_local(r['publish_at'])}",
                           error=None, **fields)
        else:  # YouTube dropped the schedule: the upload is locked private
            db.update_post(pid, status="locked_private", stage="Uploaded, but YouTube didn't accept the schedule",
                           error=LOCKED_MSG, **fields)
    elif post["privacy"] in ("public", "unlisted") and r["privacy"] == "private":
        db.update_post(pid, status="locked_private", stage="Uploaded, but YouTube kept it private",
                       error=LOCKED_MSG, **fields)
    else:
        db.update_post(pid, status="uploaded", stage="Uploaded to YouTube", error=None, **fields)
    log.info("[post %s] uploaded: %s (%s)", pid, url, r["privacy"])


def check_scheduled() -> None:
    """After a scheduled time passes, confirm with YouTube that the video really went public."""
    for post in db.due_scheduled(before=time.time() - 120):
        try:
            st = check_status(post["youtube_id"])
        except NeedsReconnect:
            return  # the Post page already asks to reconnect; try again later
        except Exception as e:
            log.warning("[post %s] couldn't check schedule: %s", post["id"], e)
            continue
        if st is None:
            continue
        if st.get("missing"):
            db.update_post(post["id"], status="failed", stage="Removed from YouTube",
                           error="This video is no longer on YouTube (it was deleted in YouTube Studio).")
        elif st.get("privacy") == "public":
            db.update_post(post["id"], status="uploaded", stage="Published on schedule", actual_privacy="public")
            log.info("[post %s] went public on schedule", post["id"])
        elif not st.get("publish_at"):  # schedule removed and still private
            db.update_post(post["id"], status="locked_private", stage="YouTube didn't publish it on schedule",
                           actual_privacy=st.get("privacy"), error=LOCKED_MSG)
        # else: YouTube can take a few minutes; check again next round


