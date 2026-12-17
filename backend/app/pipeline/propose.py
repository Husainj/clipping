"""Step 6: the LLM proposer - read the transcript window by window and suggest clip candidates."""

from __future__ import annotations

from typing import Any

from ..config import settings
from .common import ProgressFn, fmt_ts
from .critic import language_note
from .llm import LLMError, complete_json

CATEGORIES = ["funny", "insight", "story", "hot_take", "emotional", "advice", "surprising_fact", "other"]

SYSTEM = (
    "You are a world-class short-form video editor. You find moments inside long videos that "
    "work as standalone viral clips for TikTok, YouTube Shorts and Instagram Reels. You are "
    "picky: a clip only works if a stranger scrolling their feed understands it instantly, "
    "is hooked in the first 3 seconds, and gets a satisfying payoff by the end."
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "clips": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "start_sentence": {"type": "integer"},
                    "end_sentence": {"type": "integer"},
                    "title": {"type": "string"},
                    "hook": {"type": "string"},
                    "category": {"type": "string", "enum": CATEGORIES},
                    "why": {"type": "string"},
                    "virality": {"type": "integer", "minimum": 1, "maximum": 10},
                },
                "required": ["start_sentence", "end_sentence", "title", "hook", "category", "why", "virality"],
            },
        }
    },
    "required": ["clips"],
}


def _prompt(window: list[dict[str, Any]], info: dict[str, Any], max_per_window: int, lang: str | None = None,
            hints: str = "") -> str:
    lines = [f"[S{s['i']} {fmt_ts(s['start'])}-{fmt_ts(s['end'])}] {s['text']}" for s in window]
    desc = (info.get("description") or "").strip().replace("\n", " ")[:600]
    return f"""VIDEO TITLE: {info.get('title') or 'unknown'}
CHANNEL: {info.get('channel') or info.get('uploader') or 'unknown'}
DESCRIPTION: {desc or 'n/a'}
{language_note(lang)}

Below is part of the transcript. Each line is one sentence: [S<number> <start>-<end>] text.

TRANSCRIPT:
{chr(10).join(lines)}
{hints}
TASK: Pick up to {max_per_window} clips from this part of the transcript.

Rules for every clip:
- It is a contiguous range of sentences, from start_sentence to end_sentence (use the S numbers).
- It is between {settings.min_clip_s:.0f} and {settings.max_clip_s:.0f} seconds long (25-60 s is ideal). Check the timestamps.
- It must make complete sense to someone who has NOT seen the rest of the video. Don't start on a
  sentence that depends on earlier context ("So as I said...", "That's why he...", "And then...").
- It opens with a hook: a bold claim, a question, a surprising fact, conflict, or an emotional moment.
- It ends at a natural conclusion: the punchline, the answer, the lesson, or the end of the story. Never mid-thought.
- Return fewer clips, or none, rather than weak ones. Clips must not overlap each other.

For each clip give: a catchy title (max 70 characters, no clickbait lies), the hook (what grabs viewers
in the first 3 seconds), the category, why it would perform well, and an honest virality score 1-10."""


def propose(
    windows: list[list[dict[str, Any]]],
    sentences: list[dict[str, Any]],
    info: dict[str, Any],
    progress: ProgressFn,
    lang: str | None = None,
    hints: str = "",
    max_per_window: int | None = None,
) -> list[dict[str, Any]]:
    max_per_window = max_per_window or max(2, round(settings.window_minutes / 2))
    candidates: list[dict[str, Any]] = []
    for wi, window in enumerate(windows):
        progress(f"Finding moments ({wi + 1}/{len(windows)})", wi / max(len(windows), 1))
        lo, hi = window[0]["i"], window[-1]["i"]
        try:
            result = complete_json(SYSTEM, _prompt(window, info, max_per_window, lang, hints), SCHEMA)
        except LLMError:
            continue  # one bad window shouldn't sink the whole video
        for c in result.get("clips", []):
            try:
                a, b = int(c["start_sentence"]), int(c["end_sentence"])
            except (KeyError, TypeError, ValueError):
                continue
            if a > b:
                a, b = b, a
            if a < lo or b > hi:
                continue
            dur = sentences[b]["end"] - sentences[a]["start"]
            if dur < settings.min_clip_s - 3 or dur > settings.max_clip_s + 15:
                continue
            candidates.append({
                "start_sentence": a,
                "end_sentence": b,
                "title": str(c.get("title", "")).strip()[:100],
                "hook": str(c.get("hook", "")).strip(),
                "category": c.get("category") if c.get("category") in CATEGORIES else "other",
                "why": str(c.get("why", "")).strip(),
                "virality": max(1, min(10, int(c.get("virality", 5) or 5))),
            })
    return _dedupe_by_overlap(candidates, key="virality")


def _dedupe_by_overlap(cands: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    """Overlapping windows produce near-duplicate proposals; keep the better-scored one."""
    kept: list[dict[str, Any]] = []
    for c in sorted(cands, key=lambda x: -x[key]):
        a, b = c["start_sentence"], c["end_sentence"]
        dup = False
        for k in kept:
            inter = min(b, k["end_sentence"]) - max(a, k["start_sentence"]) + 1
            if inter > 0 and inter / min(b - a + 1, k["end_sentence"] - k["start_sentence"] + 1) > 0.5:
                dup = True
                break
        if not dup:
            kept.append(c)
    return kept
