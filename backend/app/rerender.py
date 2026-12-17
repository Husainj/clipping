"""Re-render a project's existing clips in place (same cuts and captions, current framing).

Useful after changing how clips are framed, e.g. to get facecam-on-top layouts for clips
made before that existed.

    uv run python -m app.rerender <project_id> [<project_id> ...]
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from . import db
from .live.timeline import Timeline
from .pipeline import render
from .storage import ProjectStore

log = logging.getLogger("clipper.rerender")


def rerender_project(project_id: str) -> int:
    store = ProjectStore(project_id)
    if store.video.exists():
        words = store.read_json(store.transcript_json)["words"] if store.transcript_json.exists() else []
        timeline = None
    elif store.segments_dir.exists():  # live recording not yet joined: cut from the segments
        words = store.read_json(store.live_transcript_json).get("words", []) if store.live_transcript_json.exists() else []
        timeline = Timeline(store.segments_dir)
    else:
        raise SystemExit(f"{project_id}: no recording found")

    n = 0
    for clip in db.list_clips(project_id):
        start, end = float(clip["start_s"]), float(clip["end_s"])
        clip_words = [w for w in words if w["e"] > start and w["s"] < end]
        out_dir = store.clip_dir(clip["id"])
        if timeline is None:
            files = render.render_clip(store.video, start, end, clip_words, out_dir)
        else:
            tmp = store.live_dir / f"tmp_{clip['id']}.mp4"
            try:
                base = timeline.extract_video(start, end, tmp)
                shifted = [{**w, "s": w["s"] - base, "e": w["e"] - base} for w in clip_words]
                files = render.render_clip(tmp, start - base, end - base, shifted, out_dir)
            finally:
                tmp.unlink(missing_ok=True)
        n += 1
        print(f"  {clip['id']}  {files['layout']:<6}  {clip['title']}", flush=True)
    return n


def main(argv: list[str]) -> None:
    logging.basicConfig(level=logging.WARNING)
    if not argv:
        raise SystemExit(__doc__)
    for pid in argv:
        project = db.get_project(pid)
        if project is None:
            print(f"{pid}: no such project")
            continue
        if project["status"] in ("queued", "processing", "live"):
            print(f"{pid}: busy ({project['status']}), skipped")
            continue
        print(f"{pid}: {project.get('title') or project['source_url']}")
        print(f"  {rerender_project(pid)} clip(s) re-rendered")


if __name__ == "__main__":
    main(sys.argv[1:])
