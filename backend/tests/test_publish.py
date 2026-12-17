import json
import sqlite3

import pytest

from app import db
from app.pipeline import llm
from app.publish import jobs as publisher
from app.publish import metadata as md
from app.publish import youtube
from app.publish.prepare import link_kind


@pytest.mark.parametrize("url,kind", [
    ("https://www.youtube.com/shorts/abcDEF12345", "youtube"),
    ("youtube.com/shorts/abcDEF12345", "youtube"),
    ("https://youtu.be/abcDEF12345", "youtube"),
    ("https://www.youtube.com/watch?v=abcDEF12345", "youtube"),
    ("https://www.instagram.com/reel/C9xYz12AbCd/", "instagram"),
    ("https://instagram.com/reels/C9xYz12AbCd", "instagram"),
    ("https://www.instagram.com/p/C9xYz12AbCd/?igsh=abc", "instagram"),
    ("https://www.instagram.com/someuser/reel/C9xYz12AbCd/", "instagram"),
    ("https://www.tiktok.com/@a/video/123", None),
    ("https://www.instagram.com/someuser/", None),
])
def test_link_kind(url, kind):
    assert link_kind(url) == kind


def test_clean_title_limits_and_hashtags():
    t = md.clean_title("  This <is> a   really " + "long " * 40 + "title #shorts #gta  ")
    assert len(t) <= md.TITLE_MAX and "<" not in t and "#" not in t
    assert md.clean_title("", fallback="Original") == "Original"


def test_hashtags_always_end_with_shorts():
    h = md.clean_hashtags(["#GTA 6", "gaming", "#shorts", "fun", "lol", "wow", "more"], want_shorts=True)
    assert h[-1] == "#Shorts" and len(h) == md.MAX_HASHTAGS and "#GTA6" in h
    assert "#Shorts" not in md.clean_hashtags(["gaming"], want_shorts=False)


def test_tags_fit_youtube_limit():
    tags = md.clean_tags([f"tag number {i}" for i in range(80)] + ["#dup", "dup", "a<b>"])
    assert md.tags_length(tags) <= md.TAGS_MAX
    assert len([t for t in tags if t.lower() == "dup"]) <= 1
    assert all("<" not in t and "#" not in t for t in tags)


def test_description_and_credit():
    d = md.compose_description("Watch till the end!\n#a #b", ["#GTA6", "#Shorts"])
    assert d.endswith("#GTA6 #Shorts") and d.count("#") == 2
    post = {"source": "link", "add_credit": 1, "uploader": "creator", "source_url": "https://x/y", "description": d}
    assert "🎥 Credit: @creator" in md.final_description(post) and "Original: https://x/y" in md.final_description(post)
    assert md.final_description({**post, "add_credit": 0}) == d


def test_is_short_format():
    assert md.is_short_format({"width": 1080, "height": 1920, "duration_s": 59})
    assert not md.is_short_format({"width": 1920, "height": 1080, "duration_s": 59})
    assert not md.is_short_format({"width": 1080, "height": 1920, "duration_s": 200})


def test_llm_provider_override(monkeypatch):
    seen = {}

    def fake(system, user, schema, model, images):
        seen.update(model=model, images=images)
        return '{"ok": true}'

    monkeypatch.setitem(llm._PROVIDERS, "groq", fake)
    assert llm.complete_json("s", "u", {}, provider="groq") == {"ok": True}
    assert seen["model"] == llm.DEFAULT_MODELS["groq"]
    llm.complete_json("s", "u", {}, provider="groq", model="m", images=[b"x"])
    assert seen == {"model": "m", "images": [b"x"]}


class _FakeHttpError:
    def __init__(self, reason):
        self.content = json.dumps({"error": {"message": "m", "errors": [{"reason": reason}]}}).encode()


def test_youtube_error_messages():
    assert "quota" in youtube._http_error_message(_FakeHttpError("quotaExceeded")).lower()
    assert "no youtube channel" in youtube._http_error_message(_FakeHttpError("youtubeSignupRequired")).lower()
    assert youtube._http_error_message(_FakeHttpError("weird")).startswith("YouTube error")


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    path = tmp_path / "t.db"

    def connect():
        conn = sqlite3.connect(path, timeout=30, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    monkeypatch.setattr(db, "_connect", connect)
    monkeypatch.setattr(publisher, "PostStore", lambda pid: type("S", (), {"video": tmp_path / f"{pid}.mp4"})())
    db.init_db()
    return path


def _ready_post(privacy="public", publish_at=None):
    p = db.create_post("link", source_url="https://youtu.be/abcdefghijk", title="T", description="D",
                       tags_json='["a"]', width=1080, height=1920, duration_s=30, uploader="u", privacy=privacy,
                       publish_at=publish_at)
    db.update_post(p["id"], status="upload_queued")
    return db.claim_post("upload_queued", "uploading")


def _fake_upload(privacy_back, upload_status="processed", rejection=None, keep_schedule=True):
    def upload(video, snippet, privacy, kids, on_progress, publish_at=None):
        on_progress(0.5)
        on_progress(1.0)
        assert "Credit: @u" in snippet["description"]
        return {"id": "VID", "url": "https://youtube.com/shorts/VID", "privacy": privacy_back,
                "upload_status": upload_status, "rejection": rejection,
                "publish_at": publish_at if keep_schedule else None}
    return upload


def test_upload_success_and_locked_private(tmp_db, monkeypatch):
    monkeypatch.setattr(publisher, "upload", _fake_upload("public"))
    post = _ready_post()
    publisher.do_upload(post)
    assert db.get_post(post["id"])["status"] == "uploaded"

    monkeypatch.setattr(publisher, "upload", _fake_upload("private"))
    post = _ready_post()
    publisher.do_upload(post)
    after = db.get_post(post["id"])
    assert after["status"] == "locked_private" and "audit" in after["error"].lower()
    assert after["youtube_url"] == "https://youtube.com/shorts/VID"


def test_upload_rejected_and_failure_returns_to_ready(tmp_db, monkeypatch):
    monkeypatch.setattr(publisher, "upload", _fake_upload("public", "rejected", "duplicate"))
    post = _ready_post()
    publisher.do_upload(post)
    assert db.get_post(post["id"])["status"] == "failed"

    def boom(*a, **k):
        raise youtube.NeedsReconnect("login expired")

    monkeypatch.setattr(publisher, "upload", boom)
    post = _ready_post()
    publisher.do_upload(post)
    after = db.get_post(post["id"])
    assert after["status"] == "ready" and "expired" in after["error"]


def test_claim_and_requeue(tmp_db):
    p = db.create_post("link", source_url="https://youtu.be/abcdefghijk")
    assert db.claim_post("queued", "preparing")["id"] == p["id"]
    assert db.claim_post("queued", "preparing") is None
    assert db.requeue_posts({"preparing": "queued"}) == 1
    assert db.get_post(p["id"])["status"] == "queued"


def test_upload_against_simulated_youtube(tmp_path, monkeypatch):
    """Runs the real resumable videos.insert flow against googleapiclient's HTTP mock."""
    from googleapiclient.discovery import build
    from googleapiclient.http import HttpMockSequence

    video = tmp_path / "v.mp4"
    video.write_bytes(b"\0" * (youtube.CHUNK + 1000))  # two chunks
    http = HttpMockSequence([
        ({"status": "200", "location": "https://upload.example/session"}, b""),       # start resumable session
        ({"status": "308", "range": f"bytes=0-{youtube.CHUNK - 1}"}, b""),             # first chunk accepted
        ({"status": "200"}, json.dumps({"id": "abc123"}).encode()),                   # last chunk -> video
        ({"status": "200"}, json.dumps({"items": [{"status": {"privacyStatus": "private",
                                                              "uploadStatus": "uploaded"}}]}).encode()),
    ])
    monkeypatch.setattr(youtube, "load_credentials", lambda: None)
    monkeypatch.setattr(youtube, "_client", lambda creds: build("youtube", "v3", http=http, static_discovery=True))
    seen = []
    r = youtube.upload(video, {"title": "T", "description": "D", "tags": ["a"], "categoryId": "20"},
                       "public", False, seen.append)
    assert r["id"] == "abc123" and r["privacy"] == "private" and r["upload_status"] == "uploaded"
    assert seen and seen[-1] == 1.0 and any(0 < p < 1 for p in seen)


# ---------------------------------------------------------------- scheduling

def test_rfc3339_roundtrip():
    from app.publish.schedule import parse_rfc3339, rfc3339
    assert rfc3339(1_800_000_000) == "2027-01-15T08:00:00.000Z"
    assert parse_rfc3339(rfc3339(1_800_000_000)) == 1_800_000_000
    assert parse_rfc3339(None) is None and parse_rfc3339("garbage") is None


def test_next_free_slots_skip_taken_and_too_soon():
    from datetime import datetime
    from app.publish.schedule import next_free_slots
    now = datetime(2026, 11, 19, 8, 50).astimezone().timestamp()           # 08:50 local
    nine = datetime(2026, 11, 19, 9, 0).astimezone().timestamp()
    six = datetime(2026, 11, 19, 18, 0).astimezone().timestamp()
    slots = next_free_slots([six + 600], count=3, now=now, spec="09:00,18:00")
    # 09:00 today is only 10 min away (too soon), 18:00 today is taken -> tomorrow 09:00, 18:00, then day after
    assert [datetime.fromtimestamp(t).strftime("%d %H:%M") for t in slots] == ["20 09:00", "20 18:00", "21 09:00"]
    assert nine not in slots


def test_check_time():
    from app.publish.schedule import check_time
    assert check_time(1000 + 5 * 60, now=1000) is not None
    assert check_time(1000 + 3600, now=1000) is None
    assert check_time(1000 + 400 * 86400, now=1000) is not None


def test_scheduled_upload_and_dropped_schedule(tmp_db, monkeypatch):
    import time as _t
    at = _t.time() + 3600
    monkeypatch.setattr(publisher, "upload", _fake_upload("private"))
    post = _ready_post(publish_at=at)
    publisher.do_upload(post)
    after = db.get_post(post["id"])
    assert after["status"] == "scheduled" and after["error"] is None

    monkeypatch.setattr(publisher, "upload", _fake_upload("private", keep_schedule=False))
    post = _ready_post(publish_at=at)
    publisher.do_upload(post)
    assert db.get_post(post["id"])["status"] == "locked_private"

    post = _ready_post(publish_at=_t.time() + 60)  # waited in the queue until it's too late
    publisher.do_upload(post)
    after = db.get_post(post["id"])
    assert after["status"] == "ready" and "new time" in after["error"]


def test_check_scheduled_transitions(tmp_db, monkeypatch):
    import time as _t
    states = {"A": {"privacy": "public"}, "B": {"privacy": "private", "publish_at": None},
              "C": {"privacy": "private", "publish_at": _t.time()}, "D": {"missing": True, "privacy": None}}
    ids = {}
    for vid in states:
        p = db.create_post("link", source_url=f"https://youtu.be/{vid * 11}", publish_at=_t.time() - 600)
        db.update_post(p["id"], status="scheduled", youtube_id=vid)
        ids[vid] = p["id"]
    monkeypatch.setattr(publisher, "check_status", lambda vid: states[vid])
    publisher.check_scheduled()
    got = {vid: db.get_post(pid)["status"] for vid, pid in ids.items()}
    assert got == {"A": "uploaded", "B": "locked_private", "C": "scheduled", "D": "failed"}


def test_upload_sends_publish_at(tmp_path, monkeypatch):
    seen = {}

    class Stop(Exception):
        pass

    class Videos:
        def insert(self, part, body, media_body, notifySubscribers):
            seen.update(body)
            raise Stop

    monkeypatch.setattr(youtube, "load_credentials", lambda: None)
    monkeypatch.setattr(youtube, "_client", lambda creds: type("YT", (), {"videos": lambda self: Videos()})())
    video = tmp_path / "v.mp4"
    video.write_bytes(b"0")
    with pytest.raises(Stop):
        youtube.upload(video, {"title": "T"}, "public", False, lambda p: None, publish_at=1_800_000_000)
    assert seen["status"]["privacyStatus"] == "private"
    assert seen["status"]["publishAt"] == "2027-01-15T08:00:00.000Z"


# ---------------------------------------------------------------- stopping

def test_cancel_post_outcomes(tmp_db):
    q = db.create_post("link", source_url="https://youtu.be/aaaaaaaaaaa")
    assert db.cancel_post(q["id"]) == "stopped" and db.get_post(q["id"])["status"] == "stopped"

    u = db.create_post("link", source_url="https://youtu.be/bbbbbbbbbbb")
    db.update_post(u["id"], status="upload_queued")
    assert db.cancel_post(u["id"]) == "stopped"
    assert db.get_post(u["id"])["status"] == "ready" and "Nothing was posted" in db.get_post(u["id"])["error"]

    r = db.create_post("link", source_url="https://youtu.be/ccccccccccc")
    db.update_post(r["id"], status="uploading")
    assert db.cancel_post(r["id"]) == "stopping" and db.get_post(r["id"])["cancel_requested"] == 1

    done = db.create_post("link", source_url="https://youtu.be/ddddddddddd")
    db.update_post(done["id"], status="uploaded")
    assert db.cancel_post(done["id"]) == "idle"


def test_cancel_project_outcomes(tmp_db):
    from app import jobqueue
    queued = db.create_project("https://youtu.be/aaaaaaaaaaa", 5)
    jobqueue.enqueue(queued["id"])
    assert db.cancel_project(queued["id"]) == "stopped"
    assert db.get_project(queued["id"])["status"] == "stopped" and not jobqueue.has_active_job(queued["id"])

    running = db.create_project("https://youtu.be/bbbbbbbbbbb", 5)
    jobqueue.enqueue(running["id"])
    jobqueue.claim_next()
    db.update_project(running["id"], status="processing")
    assert db.cancel_project(running["id"]) == "stopping"
    assert db.get_project(running["id"])["cancel_requested"] == 1

    live = db.create_project("https://youtu.be/ccccccccccc", 5, kind="live")
    assert db.cancel_project(live["id"]) == "live"
