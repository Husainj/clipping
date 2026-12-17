"""Finding and rendering clips while the stream is still running.

- "Clip that": the user presses a button; we take the last N seconds, let the LLM pick the
  cleanest self-contained range that ends at that moment, snap it and render it.
- Auto-suggest: every few minutes, run the normal proposer + critic over the newest stretch of
  transcript (with chat bursts and loud moments as hints) and render whatever passes review.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from .. import db
from ..config import settings
from ..pipeline import critic, propose, render, segment, snap
from ..pipeline.common import fmt_ts
from ..pipeline.llm import LLMError, complete_json
from ..pipeline.run import apply_critic_trims
from .chat import signal_hints

if TYPE_CHECKING:
    from .session import LiveSession

log = logging.getLogger("clipper.live")

MANUAL_MIN_S = 8.0

REFINE_SYSTEM = (
    "You are a short-form video editor working on a live stream. A viewer just pressed "
    "'Clip that!'. Pick the cleanest clip that captures the moment they reacted to."
)
REFINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "start_sentence": {"type": "integer"},
        "end_sentence": {"type": "integer"},
        "title": {"type": "string"},
        "hook": {"type": "string"},
        "category": {"type": "string", "enum": propose.CATEGORIES},
    },
    "required": ["start_sentence", "end_sentence", "title", "hook", "category"],
}


def overlap_ratio(a0: float, a1: float, b0: float, b1: float) -> float:
    inter = max(0.0, min(a1, b1) - max(a0, b0))
    return inter / max(min(a1 - a0, b1 - b0), 1e-6)


class LiveClipper:
    def __init__(self, session: "LiveSession"):
        self.s = session

    # ------------------------------------------------------------ rendering

    def _render_and_save(self, start_s: float, end_s: float, w0: int, w1: int, words: list[dict[str, Any]],
                         origin: str, fields: dict[str, Any]) -> str:
        store, timeline = self.s.store, self.s.timeline
        clip_id = db.new_id()
        tmp = store.live_dir / f"tmp_{clip_id}.mp4"
        try:
            base = timeline.extract_video(start_s, end_s, tmp)
            clip_words = [{**w, "s": w["s"] - base, "e": w["e"] - base} for w in words[w0 : w1 + 1]] if w1 >= w0 else []
            files = render.render_clip(tmp, start_s - base, end_s - base, clip_words, store.clip_dir(clip_id))
        finally:
            tmp.unlink(missing_ok=True)
        rank = len(db.clip_ids(self.s.project_id)) + 1
        db.add_clip(self.s.project_id, {
            "id": clip_id, "rank": rank, "start_s": start_s, "end_s": end_s,
            "video_path": store.rel(files["video"]), "srt_path": store.rel(files["srt"]),
            "thumb_path": store.rel(files["thumb"]), **fields,
        }, origin)
        return clip_id

    def _existing_overlaps(self, start_s: float, end_s: float) -> bool:
        return any(overlap_ratio(start_s, end_s, c["start_s"], c["end_s"]) > 0.5
                   for c in db.list_clips(self.s.project_id) if c.get("origin") != "vod")

    # ---------------------------------------------------------- "Clip that"

    def handle_request(self, req: dict[str, Any]) -> None:
        at, length = float(req["at_s"]), float(req["length_s"])
        words, _ = self.s.transcriber.snapshot()
        sentences = segment.build_sentences(words) if words else []
        lo = max(0.0, at - length - 20)
        window = [s for s in sentences if s["end"] > lo and s["start"] < at + 1.0]

        choice = self._refine(window, at, length) if len(window) >= 2 else None
        if choice is None and window:
            # Fallback: every sentence that overlaps the requested span, no AI involved.
            inside = [s for s in window if s["end"] > at - length and s["start"] < at]
            if inside:
                choice = {"a": inside[0]["i"], "b": inside[-1]["i"], "title": None, "hook": None, "category": None}

        if choice is not None:
            cut = snap.snap(choice["a"], choice["b"], sentences, words)
            start_s, end_s, w0, w1, text = cut["start_s"], cut["end_s"], cut["w0"], cut["w1"], cut["text"]
        else:
            # No speech at all (music, gameplay): cut the raw span.
            start_s, end_s, w0, w1, text = max(0.0, at - length), at, 0, -1, ""
        end_s = min(end_s, self.s.timeline.end)
        if end_s - start_s < 3:
            raise ValueError("Not enough recorded video around that moment.")

        clip_id = self._render_and_save(start_s, end_s, w0, w1, words, "live_manual", {
            "title": (choice or {}).get("title") or f"Clip at {fmt_ts(at).split('.')[0]}",
            "hook": (choice or {}).get("hook"),
            "category": (choice or {}).get("category"),
            "reason": f"You clipped this at {fmt_ts(at).split('.')[0]} into the stream.",
            "transcript": text, "score": None, "scores": {},
        })
        db.update_clip_request(req["id"], status="done", clip_id=clip_id)
        log.info("[%s] manual clip %s (%.0f-%.0fs)", self.s.project_id, clip_id, start_s, end_s)

    def _refine(self, window: list[dict[str, Any]], at: float, length: float) -> dict[str, Any] | None:
        lines = "\n".join(f"[S{s['i']} {fmt_ts(s['start'])}-{fmt_ts(s['end'])}] {s['text']}" for s in window)
        note = critic.language_note(self.s.transcriber.language)
        user = f"""STREAM TITLE: {self.s.info.get('title') or 'unknown'}
{note}
The viewer pressed CLIP at {fmt_ts(at)}. Transcript just before that moment:

{lines}

Pick start_sentence and end_sentence (S numbers) for the clip:
- It must include what was being said right before {fmt_ts(at)} - that's the moment they want.
- It should be about {length:.0f} seconds (anything from {MANUAL_MIN_S:.0f} to {length + 15:.0f} s is fine).
- Start where a stranger can follow (not mid-thought), end on a finished sentence.
Also give a short catchy title (max 70 characters), the hook, and a category."""
        try:
            r = complete_json(REFINE_SYSTEM, user, REFINE_SCHEMA, retries=1)
            a, b = sorted((int(r["start_sentence"]), int(r["end_sentence"])))
        except (LLMError, KeyError, TypeError, ValueError) as e:
            log.warning("clip refine failed, using plain cut: %s", e)
            return None
        ids = {s["i"]: s for s in window}
        if a not in ids or b not in ids:
            return None
        # Local models often pick a much shorter range than asked: keep their ending, extend the start back.
        first = window[0]["i"]
        while a > first and ids[b]["end"] - ids[a]["start"] < 0.7 * length:
            a -= 1
        dur = ids[b]["end"] - ids[a]["start"]
        if not (MANUAL_MIN_S <= dur <= length + 25) or ids[b]["end"] < at - 20:
            return None
        return {"a": a, "b": b, "title": str(r.get("title") or "").strip()[:100] or None,
                "hook": str(r.get("hook") or "").strip() or None,
                "category": r.get("category") if r.get("category") in propose.CATEGORIES else None}

    # --------------------------------------------------------- auto-suggest

    def auto_pass(self, upto: float) -> float:
        """Look for clips in the newest stretch of transcript ending at `upto`. Returns the new mark."""
        words, _ = self.s.transcriber.snapshot()
        if not words:
            return upto
        sentences = segment.build_sentences(words)
        t0 = max(self.s.state.get("auto_mark", 0.0) - 60.0, upto - settings.live_auto_window_s)
        window = [s for s in sentences if s["start"] >= t0 and s["end"] <= upto]
        if len(window) < 4 or window[-1]["end"] - window[0]["start"] < settings.min_clip_s:
            log.info("[%s] auto pass up to %.0fs: not enough speech to clip", self.s.project_id, upto)
            return upto
        log.info("[%s] auto pass %.0f-%.0fs: asking the AI for clips", self.s.project_id, window[0]["start"], upto)

        hints = signal_hints(self.s.chat.times, self.s.transcriber.energy, window[0]["start"], upto)
        lang = self.s.transcriber.language
        cands = propose.propose([window], sentences, self.s.info, lambda *_: None, lang, hints, max_per_window=2)
        for c in cands:
            c.update(snap.snap(c["start_sentence"], c["end_sentence"], sentences, words))
        cands = [c for c in cands if not self._existing_overlaps(c["start_s"], c["end_s"])]
        log.info("[%s] auto pass %.0f-%.0fs: %d new candidate(s)", self.s.project_id, window[0]["start"], upto, len(cands))
        if not cands:
            return upto
        self.s.handle_pending_requests()  # don't keep a "Clip that" waiting behind the critic

        reviewed = critic.review(cands, sentences, lambda *_: None, self.s.info.get("title") or "", lang)
        apply_critic_trims(reviewed, sentences, words)
        for c in reviewed:
            dur = c["end_s"] - c["start_s"]
            log.info("[%s]   %r critic=%.1f %s%s", self.s.project_id, c["title"], c["critic_score"], c["verdict"],
                     "" if critic.passes(c) else " (not posted)")
            if not critic.passes(c) or not (settings.min_clip_s - 3 <= dur <= settings.max_clip_s + 10):
                continue
            if self._existing_overlaps(c["start_s"], c["end_s"]):
                continue
            clip_id = self._render_and_save(c["start_s"], c["end_s"], c["w0"], c["w1"], words, "live_auto", {
                "title": c["title"], "hook": c.get("hook"), "category": c.get("category"),
                "reason": c.get("critic_reason") or c.get("why"), "transcript": c["text"],
                "score": c["critic_score"],
                "scores": {**c["scores"], "virality": c["virality"], "critic": c["critic_score"],
                           "confident": True, "dangling": c.get("dangling", [])},
            })
            log.info("[%s] auto clip %s: %s", self.s.project_id, clip_id, c["title"])
        return upto
