"""Runs the full VOD pipeline for one project and reports progress to the DB.

Each heavy step caches its output on disk (info.json, transcript.json, candidates.json,
reviewed.json), so a retry after a crash resumes instead of starting over.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from .. import db
from ..config import settings
from ..storage import ProjectStore
from . import critic, ingest, propose, rank, render, segment, snap, transcribe

log = logging.getLogger("clipper.pipeline")

# (stage key, start fraction, end fraction) of overall progress
STAGES = {
    "ingest": (0.00, 0.20),
    "transcribe": (0.20, 0.45),
    "propose": (0.45, 0.70),
    "critic": (0.70, 0.88),
    "render": (0.88, 1.00),
}


def _reporter(project_id: str):
    last = {"t": 0.0}

    def make(stage_key: str):
        lo, hi = STAGES[stage_key]

        def report(label: str, fraction: float) -> None:
            now = time.time()
            if now - last["t"] < 0.5 and fraction < 1.0:  # throttle DB writes
                return
            last["t"] = now
            db.update_project(project_id, stage=label, progress=round(lo + (hi - lo) * max(0.0, min(fraction, 1.0)), 4))

        return report

    return make


def apply_critic_trims(reviewed: list[dict[str, Any]], sentences: list[dict[str, Any]],
                       words: list[dict[str, Any]]) -> None:
    """Apply the sentences the critic asked to trim, then re-snap the cut points (in place)."""
    for c in reviewed:
        a = c["start_sentence"] + c["trim_start"]
        b = c["end_sentence"] - c["trim_end"]
        trimmed = snap.snap(a, b, sentences, words)
        if trimmed["end_s"] - trimmed["start_s"] >= settings.min_clip_s:
            c.update(trimmed, start_sentence=a, end_sentence=b)


def run_project(project_id: str) -> None:
    project = db.get_project(project_id)
    if project is None:
        return
    store = ProjectStore(project_id)
    progress = _reporter(project_id)
    t0 = time.time()

    # A finished live stream: turn the recorded segments + live transcript into a normal source video.
    if project.get("kind") == "live" and not store.video.exists():
        from ..live.finalize import build_recording
        build_recording(store, progress("ingest"))

    # 1-2. ingest
    info = ingest.ingest(project["source_url"], store, progress("ingest"))
    rng = info.get("range") or {}
    db.update_project(project_id, title=info.get("title"), duration_s=info.get("duration"),
                      thumbnail=info.get("thumbnail"),
                      **({"range_start_s": rng["start"], "range_end_s": rng["end"]} if rng else {}))
    log.info("[%s] ingest done (%.0fs)", project_id, time.time() - t0)

    # 3. transcribe
    tr = transcribe.transcribe(store, progress("transcribe"))
    words = tr["words"]
    log.info("[%s] transcript: %d words (%.0fs)", project_id, len(words), time.time() - t0)

    # 5. segment
    sentences = segment.build_sentences(words)
    windows = segment.build_windows(sentences, settings.window_minutes * 60)

    # 6. propose (+7. snap)
    if store.candidates_json.exists():
        candidates = store.read_json(store.candidates_json)
    else:
        candidates = propose.propose(windows, sentences, info, progress("propose"), tr.get("language"))
        for c in candidates:
            c.update(snap.snap(c["start_sentence"], c["end_sentence"], sentences, words))
        store.write_json(store.candidates_json, candidates)
    log.info("[%s] %d candidates (%.0fs)", project_id, len(candidates), time.time() - t0)
    if not candidates:
        raise _user_error("The AI couldn't find any moments that work as standalone clips in this video.")

    # 8. critic
    if store.reviewed_json.exists():
        reviewed = store.read_json(store.reviewed_json)
    else:
        reviewed = critic.review(candidates, sentences, progress("critic"), info.get("title") or "", tr.get("language"))
        apply_critic_trims(reviewed, sentences, words)
        store.write_json(store.reviewed_json, reviewed)

    in_range = [c for c in reviewed if settings.min_clip_s - 3 <= c["end_s"] - c["start_s"] <= settings.max_clip_s + 10]
    good = [c for c in in_range if critic.passes(c)]
    for c in good:
        c["confident"] = True
    log.info("[%s] %d/%d passed critic (%.0fs)", project_id, len(good), len(reviewed), time.time() - t0)
    # Always give the user a few clips to look at: top up with the best of the rest, flagged as lower
    # confidence. Never throw away a long run just because the critic was harsh - let the user judge.
    want_min = min(3, project["max_clips"])
    if len(good) < want_min:
        rest = sorted((c for c in in_range if c not in good), key=lambda c: -c["critic_score"])
        for c in rest[: want_min - len(good)]:
            c["confident"] = False
            good.append(c)
    if not good:
        raise _user_error("The AI reviewer could not score any clip candidates. Check that the LLM is running, then press Retry.")

    # 9. rank
    chosen = rank.select(good, info.get("heatmap"), project["max_clips"])

    # 10. render (replacing earlier pipeline clips; clips made live during a stream are kept)
    store.remove_clip_dirs(db.clip_ids(project_id, origin="vod"))
    report = progress("render")
    out: list[dict[str, Any]] = []
    for i, c in enumerate(chosen):
        report(f"Rendering clips ({i + 1}/{len(chosen)})", i / len(chosen))
        clip_id = db.new_id()
        files = render.render_clip(store.video, c["start_s"], c["end_s"], words[c["w0"] : c["w1"] + 1], store.clip_dir(clip_id))
        out.append({
            "id": clip_id,
            "rank": i + 1,
            "start_s": c["start_s"],
            "end_s": c["end_s"],
            "title": c["title"],
            "hook": c.get("hook"),
            "reason": c.get("critic_reason") or c.get("why"),
            "category": c.get("category"),
            "transcript": c["text"],
            "score": c["score"],
            "scores": {**c["scores"], "virality": c["virality"], "critic": c["critic_score"], "heat": c.get("heat", 0),
                       "confident": c.get("confident", True), "dangling": c.get("dangling", [])},
            "video_path": store.rel(files["video"]),
            "srt_path": store.rel(files["srt"]),
            "thumb_path": store.rel(files["thumb"]),
        })
    db.replace_clips(project_id, out)
    log.info("[%s] done: %d clips in %.0fs", project_id, len(out), time.time() - t0)


def _user_error(msg: str) -> Exception:
    from .common import PipelineError
    return PipelineError(msg)
