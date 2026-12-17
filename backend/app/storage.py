"""Local-disk storage. Every artifact lives under data/projects/<project_id>/.

Paths handed to the API/DB are *relative* to data_dir so the same records work
if storage later moves to R2/S3 (swap this module, keep the keys).
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

from .config import settings


class ProjectStore:
    def __init__(self, project_id: str):
        self.project_id = project_id
        self.root = settings.projects_dir / project_id
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "clips").mkdir(exist_ok=True)

    # well-known artifact paths
    @property
    def info_json(self) -> Path:
        return self.root / "info.json"

    @property
    def video(self) -> Path:
        return self.root / "source.mp4"

    @property
    def audio(self) -> Path:
        return self.root / "audio.wav"

    @property
    def transcript_json(self) -> Path:
        return self.root / "transcript.json"

    @property
    def candidates_json(self) -> Path:
        return self.root / "candidates.json"

    @property
    def reviewed_json(self) -> Path:
        return self.root / "reviewed.json"

    def clip_dir(self, clip_id: str) -> Path:
        d = self.root / "clips" / clip_id
        d.mkdir(parents=True, exist_ok=True)
        return d

    def rel(self, path: Path) -> str:
        return path.relative_to(settings.data_dir).as_posix()

    # json helpers
    def write_json(self, path: Path, data: Any) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1))
        tmp.replace(path)

    def read_json(self, path: Path) -> Any:
        return json.loads(path.read_text())

    def remove_clip_dirs(self, clip_ids: list[str]) -> None:
        for cid in clip_ids:
            shutil.rmtree(self.root / "clips" / cid, ignore_errors=True)

    # live-stream artifacts
    @property
    def live_dir(self) -> Path:
        d = self.root / "live"
        d.mkdir(exist_ok=True)
        return d

    @property
    def segments_dir(self) -> Path:
        d = self.live_dir / "segments"
        d.mkdir(exist_ok=True)
        return d

    @property
    def live_transcript_json(self) -> Path:
        return self.live_dir / "transcript.json"

    def delete(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)
