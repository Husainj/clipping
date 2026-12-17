"""YouTube: connect the user's channel (OAuth) and upload videos with the Data API v3.

Setup (once): a Google Cloud project with "YouTube Data API v3" enabled, OAuth consent screen in
Testing mode with the user's Gmail as a test user, and an OAuth client of type *Desktop app*
whose JSON is saved as data/youtube/client_secret.json. Desktop clients accept any
http://127.0.0.1:<port> redirect, so the local API port can change freely.

Testing-mode logins expire after 7 days: we then report needs_reconnect instead of failing
mysteriously. Separately, YouTube locks uploads from API projects that haven't passed its API
compliance audit to Private; we read the privacy back after each upload and report that.
"""

from __future__ import annotations

import json
import logging
import os
import random
import secrets
import socket
import time
from pathlib import Path
from typing import Any, Callable

from ..config import settings
from ..pipeline.common import PipelineError
from .schedule import parse_rfc3339, rfc3339

log = logging.getLogger("clipper.publish")

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
]
AUDIT_FORM_URL = "https://support.google.com/youtube/contact/yt_api_form"
CHUNK = 8 * 1024 * 1024

# Local http redirect + scope differences are expected for a localhost desktop flow.
os.environ.setdefault("OAUTHLIB_INSECURE_TRANSPORT", "1")
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")


def token_path() -> Path:
    return settings.youtube_dir / "token.json"


def channel_path() -> Path:
    return settings.youtube_dir / "channel.json"


def is_configured() -> bool:
    return settings.youtube_client_secret_path.exists()


# --------------------------------------------------------------- connect

_pending: dict[str, dict[str, Any]] = {}  # OAuth state -> {"flow", "return_to", "created"}


def start_connect(redirect_uri: str, return_to: str) -> str:
    """Returns the Google consent URL to send the browser to."""
    from google_auth_oauthlib.flow import Flow

    if not is_configured():
        raise PipelineError("YouTube isn't set up yet: save your OAuth client file as "
                            f"{settings.youtube_client_secret_path} (see the README).")
    flow = Flow.from_client_secrets_file(str(settings.youtube_client_secret_path), scopes=SCOPES,
                                         redirect_uri=redirect_uri)
    state = secrets.token_urlsafe(16)
    url, _ = flow.authorization_url(access_type="offline", prompt="consent", state=state,
                                    include_granted_scopes="true")
    now = time.time()
    for k in [k for k, v in _pending.items() if now - v["created"] > 1800]:
        _pending.pop(k, None)
    _pending[state] = {"flow": flow, "return_to": return_to, "created": now}
    return url


def finish_connect(state: str, code: str) -> str:
    """Exchange the code for tokens, save them, look up the channel. Returns where to send the browser."""
    pending = _pending.pop(state, None)
    if pending is None:
        raise PipelineError("This sign-in link expired. Press Connect YouTube again.")
    flow = pending["flow"]
    flow.fetch_token(code=code)
    creds = flow.credentials
    settings.youtube_dir.mkdir(parents=True, exist_ok=True)
    token_path().write_text(creds.to_json())
    os.chmod(token_path(), 0o600)
    try:
        _save_channel(creds)
    except Exception as e:  # the upload scope still works; the name is cosmetic
        log.warning("could not read channel info: %s", e)
    return pending["return_to"]


def disconnect() -> None:
    token_path().unlink(missing_ok=True)
    channel_path().unlink(missing_ok=True)


def _save_channel(creds: Any) -> None:
    yt = _client(creds)
    items = yt.channels().list(part="snippet", mine=True).execute().get("items", [])
    if not items:
        raise PipelineError("This Google account has no YouTube channel yet. Create one on youtube.com first.")
    ch = items[0]
    channel_path().write_text(json.dumps({
        "id": ch["id"], "title": ch["snippet"]["title"],
        "thumbnail": ch["snippet"].get("thumbnails", {}).get("default", {}).get("url"),
    }))


def _client(creds: Any) -> Any:
    from googleapiclient.discovery import build

    return build("youtube", "v3", credentials=creds, cache_discovery=False)


class NeedsReconnect(PipelineError):
    pass


def load_credentials() -> Any:
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials

    if not token_path().exists():
        raise NeedsReconnect("YouTube isn't connected. Press Connect YouTube on the Post page.")
    creds = Credentials.from_authorized_user_file(str(token_path()), SCOPES)
    if not creds.valid:
        try:
            creds.refresh(Request())
        except RefreshError as e:
            raise NeedsReconnect("Your YouTube login expired (Google ends test-app logins every 7 days). "
                                 "Press Reconnect YouTube on the Post page, then try again.") from e
        token_path().write_text(creds.to_json())
    return creds


def status() -> dict[str, Any]:
    out: dict[str, Any] = {"configured": is_configured(), "connected": False, "needs_reconnect": False,
                           "channel": None, "message": None}
    if not out["configured"]:
        return out
    if not token_path().exists():
        return out
    try:
        load_credentials()
        out["connected"] = True
    except NeedsReconnect as e:
        out["needs_reconnect"] = True
        out["message"] = str(e)
    except Exception as e:
        out["message"] = f"Couldn't check the YouTube login: {e}"
    if channel_path().exists():
        out["channel"] = json.loads(channel_path().read_text())
    return out


# ---------------------------------------------------------------- upload

def _http_error_message(e: Any) -> str:
    try:
        err = json.loads(e.content.decode())["error"]
        reason = (err.get("errors") or [{}])[0].get("reason", "")
        message = err.get("message", "")
    except Exception:
        reason, message = "", str(e)
    friendly = {
        "quotaExceeded": "YouTube's daily upload quota for your API project is used up. It resets at midnight "
                         "Pacific time. (The API audit form also raises the quota.)",
        "uploadLimitExceeded": "Your channel has hit YouTube's upload limit for now. Try again later.",
        "youtubeSignupRequired": "This Google account has no YouTube channel yet. Create one on youtube.com first.",
        "invalidTitle": "YouTube rejected the title. Shorten it or remove unusual characters.",
        "invalidDescription": "YouTube rejected the description. Shorten it or remove unusual characters.",
        "invalidTags": "YouTube rejected the tags. Remove very long or unusual tags.",
        "invalidCategoryId": "YouTube rejected the category. Pick another one.",
        "forbidden": "YouTube refused the upload for this account.",
        "accessNotConfigured": "The YouTube Data API v3 isn't enabled in your Google Cloud project. Enable it, then retry.",
    }
    return friendly.get(reason) or f"YouTube error: {message or reason or e}"[:400]


def upload(video: Path, snippet: dict[str, Any], privacy: str, made_for_kids: bool,
           on_progress: Callable[[float], None], publish_at: float | None = None) -> dict[str, Any]:
    """Upload and return {"id", "url", "privacy", "upload_status", "rejection", "publish_at"}.

    With publish_at (unix time) the video is uploaded Private and YouTube publishes it at that time.
    """
    from googleapiclient.errors import HttpError, ResumableUploadError
    from googleapiclient.http import MediaFileUpload

    creds = load_credentials()
    yt = _client(creds)
    status_body: dict[str, Any] = {"privacyStatus": privacy, "selfDeclaredMadeForKids": bool(made_for_kids),
                                   "embeddable": True}
    if publish_at:
        status_body.update(privacyStatus="private", publishAt=rfc3339(publish_at))  # YouTube requires private here
    body = {"snippet": snippet, "status": status_body}
    media = MediaFileUpload(str(video), mimetype="video/mp4", chunksize=CHUNK, resumable=True)
    request = yt.videos().insert(part="snippet,status", body=body, media_body=media, notifySubscribers=True)

    response = None
    retries = 0
    while response is None:
        try:
            st, response = request.next_chunk()
            if st is not None:
                on_progress(st.progress())
            retries = 0
        except HttpError as e:
            if e.resp.status in (500, 502, 503, 504) and retries < 8:
                retries += 1
            else:
                raise PipelineError(_http_error_message(e)) from e
        except ResumableUploadError as e:
            raise PipelineError(_http_error_message(e)) from e
        except (OSError, socket.timeout, ConnectionError) as e:
            if retries >= 8:
                raise PipelineError(f"Upload kept failing because of the network: {e}") from e
            retries += 1
        if retries:
            wait = min(60.0, (2 ** retries) + random.random())
            log.warning("upload hiccup, retry %d in %.0fs", retries, wait)
            time.sleep(wait)
    video_id = response["id"]
    on_progress(1.0)

    st = video_status(yt, video_id) or {}
    return {"id": video_id, "url": f"https://youtube.com/shorts/{video_id}",
            "privacy": st.get("privacy", "private" if publish_at else privacy),
            "upload_status": st.get("upload_status"), "rejection": st.get("rejection"),
            "publish_at": st.get("publish_at")}


def video_status(yt: Any, video_id: str) -> dict[str, Any] | None:
    """What YouTube currently says about a video (None if it can't be read)."""
    try:
        items = yt.videos().list(part="status", id=video_id).execute().get("items", [])
    except Exception as e:
        log.warning("could not read back video status: %s", e)
        return None
    if not items:
        return {"privacy": None, "missing": True}
    s = items[0]["status"]
    return {"privacy": s.get("privacyStatus"), "upload_status": s.get("uploadStatus"),
            "rejection": s.get("rejectionReason") or s.get("failureReason"),
            "publish_at": parse_rfc3339(s.get("publishAt"))}


def check_status(video_id: str) -> dict[str, Any] | None:
    return video_status(_client(load_credentials()), video_id)
