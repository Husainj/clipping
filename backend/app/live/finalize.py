"""After a live stream ends: turn the recorded segments into a normal source video.

The worker then runs the standard VOD pipeline on it ("best clips from the full stream"),
reusing the transcript that was produced live, so only the AI and render steps run.
"""

from __future__ import annotations

from ..pipeline.common import PipelineError, ProgressFn, run_cmd
from ..storage import ProjectStore
from .timeline import Timeline


def build_recording(store: ProjectStore, progress: ProgressFn) -> None:
    timeline = Timeline(store.segments_dir)
    if not timeline.segments:
        raise PipelineError("Nothing was recorded from this stream.")
    if not store.live_transcript_json.exists():
        raise PipelineError("The live transcript is missing, so the recording can't be processed.")

    progress("Joining the recording", 0.2)
    timeline.join_all(store.video)
    progress("Extracting audio", 0.7)
    run_cmd(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(store.video), "-vn",
             "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(store.audio)])

    live = store.read_json(store.live_transcript_json)
    words = live.get("words", [])
    if len(words) < 20:
        raise PipelineError("Almost no speech was recorded from this stream, so there is nothing to clip.")
    store.write_json(store.transcript_json, {"language": live.get("language") or "unknown",
                                             "duration": timeline.end, "words": words})
    info = store.read_json(store.info_json) if store.info_json.exists() else {}
    info.update({"duration": timeline.end, "is_live": False, "live_status": "was_live"})
    store.write_json(store.info_json, info)
    progress("Recording ready", 1.0)
