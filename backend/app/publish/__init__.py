"""Posting videos to YouTube (Phase 2, part 1).

A "post" is one video headed for the user's channel: either a pasted Instagram Reel / YouTube
Short link, or a clip Clipper made. The publisher process (`python -m app.publish`) moves it
through these states:

    queued -> preparing -> ready            download, transcribe, AI writes title/description/tags
    ready  -> upload_queued -> uploading    (user reviewed and pressed Upload)
           -> uploaded | locked_private     locked_private: YouTube kept it private (unaudited API project)
           -> scheduled -> uploaded         with a publish time: uploaded private, YouTube publishes it then
    any step can end in "failed" (with an error the UI shows)
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from ..config import settings

STATUSES = ("queued", "preparing", "ready", "upload_queued", "uploading", "scheduled", "uploaded", "locked_private",
            "failed")
# On restart, posts caught mid-step go back to the queue for that step.
REQUEUE = {"preparing": "queued", "uploading": "upload_queued"}


class PostStore:
    def __init__(self, post_id: str):
        self.post_id = post_id
        self.root = settings.posts_dir / post_id
        self.root.mkdir(parents=True, exist_ok=True)

    @property
    def video(self) -> Path:
        return self.root / "video.mp4"

    @property
    def info_json(self) -> Path:
        return self.root / "info.json"

    @property
    def transcript_json(self) -> Path:
        return self.root / "transcript.json"

    @property
    def thumb(self) -> Path:
        return self.root / "thumb.jpg"

    @property
    def frames_dir(self) -> Path:
        d = self.root / "frames"
        d.mkdir(exist_ok=True)
        return d

    def rel(self, path: Path) -> str:
        return path.relative_to(settings.data_dir).as_posix()

    def write_json(self, path: Path, data: Any) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        tmp.replace(path)

    def read_json(self, path: Path) -> Any:
        return json.loads(path.read_text())

    def delete(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
