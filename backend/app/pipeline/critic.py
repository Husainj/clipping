"""Step 8: the LLM critic - judge each candidate *in isolation*, the way a scrolling viewer would."""

from __future__ import annotations

from typing import Any

from ..config import settings
from .common import ProgressFn
from .llm import LLMError, complete_json

SYSTEM = (
    "You are a strict quality reviewer for short-form video clips. You see ONLY the clip's "
    "transcript - exactly what a viewer scrolling TikTok would hear - plus the source video's title, "
    "which viewers also see in the caption. You know nothing else about the longer video. "
    "You are honest and hard to impress, but fair to every language and genre."
)

LANGUAGE_NAMES = {
    "en": "English", "hi": "Hindi", "ur": "Urdu", "bn": "Bengali", "ta": "Tamil", "te": "Telugu",
    "mr": "Marathi", "gu": "Gujarati", "pa": "Punjabi", "es": "Spanish", "pt": "Portuguese",
    "fr": "French", "de": "German", "ar": "Arabic", "id": "Indonesian", "ja": "Japanese", "ko": "Korean",
}


def language_note(lang: str | None) -> str:
    """Prompt text telling the LLM how to treat a non-English transcript (empty for English)."""
    if not lang or lang in ("en", "unknown"):
        return ""
    name = LANGUAGE_NAMES.get(lang, lang)
    return (
        f"The transcript is in {name} (it may mix in English words, sometimes written in the native "
        "script). It comes from automatic speech recognition, so expect misspellings and odd word "
        "splits. Judge the meaning, as a native viewer would. Never lower a score because the clip is "
        "not in English or because of transcription errors."
    )

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "standalone": {"type": "integer", "minimum": 1, "maximum": 10},
        "completeness": {"type": "integer", "minimum": 1, "maximum": 10},
        "hook": {"type": "integer", "minimum": 1, "maximum": 10},
        "value": {"type": "integer", "minimum": 1, "maximum": 10},
        "dangling_references": {"type": "array", "items": {"type": "string"}},
        "trim_start_sentences": {"type": "integer", "minimum": 0, "maximum": 3},
        "trim_end_sentences": {"type": "integer", "minimum": 0, "maximum": 3},
        "verdict": {"type": "string", "enum": ["keep", "reject"]},
        "better_title": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": [
        "standalone", "completeness", "hook", "value", "dangling_references",
        "trim_start_sentences", "trim_end_sentences", "verdict", "better_title", "reason",
    ],
}

WEIGHTS = {"standalone": 0.35, "completeness": 0.25, "hook": 0.25, "value": 0.15}


def _prompt(cand: dict[str, Any], sentences: list[dict[str, Any]], video_title: str, lang: str | None) -> str:
    sents = sentences[cand["start_sentence"] : cand["end_sentence"] + 1]
    numbered = "\n".join(f"{i + 1}. {s['text']}" for i, s in enumerate(sents))
    dur = cand["end_s"] - cand["start_s"]
    note = language_note(lang)
    return f"""SOURCE VIDEO TITLE: "{video_title or 'unknown'}"
{note}

CLIP ({dur:.0f} seconds, {len(sents)} sentences). Proposed title: "{cand['title']}"

{numbered}

Score this clip from 1 to 10 on each of these:
- standalone: does it make sense with NO outside context? Penalise unexplained "he", "that", "this thing",
  "as I said", or names and topics a stranger wouldn't know. Do NOT penalise names that the video's
  audience already knows: famous people, or characters and places from a well-known game, show or
  franchise named in the source video title (for example GTA characters in a GTA video).
- completeness: does it have a clear setup and payoff, and end on a finished thought (not cut mid-idea)?
- hook: would the first sentence or two stop someone from scrolling?
- value: is it entertaining, insightful, surprising or emotional enough to share?

You may also trim weak sentences off the start or end (trim_start_sentences / trim_end_sentences,
0-3 each). For example, drop an opening sentence that refers to earlier context, or a trailing
sentence that starts a new topic. Score the clip as it would be AFTER your trims.
List any dangling references you find. verdict = "keep" only if you would genuinely post this.
Suggest a better_title (max 70 characters), or repeat the original if it is already good."""


def review(
    candidates: list[dict[str, Any]],
    sentences: list[dict[str, Any]],
    progress: ProgressFn,
    video_title: str = "",
    lang: str | None = None,
) -> list[dict[str, Any]]:
    reviewed: list[dict[str, Any]] = []
    todo = sorted(candidates, key=lambda c: -c["virality"])[: settings.max_candidates_for_critic]
    for i, cand in enumerate(todo):
        progress(f"Reviewing clips ({i + 1}/{len(todo)})", i / max(len(todo), 1))
        try:
            r = complete_json(SYSTEM, _prompt(cand, sentences, video_title, lang), SCHEMA)
        except LLMError:
            continue
        scores = {k: _clamp(r.get(k)) for k in WEIGHTS}
        critic_score = sum(scores[k] * w for k, w in WEIGHTS.items())
        n_sent = cand["end_sentence"] - cand["start_sentence"] + 1
        ts = min(_clamp(r.get("trim_start_sentences"), 0, 3), n_sent - 1)
        te = min(_clamp(r.get("trim_end_sentences"), 0, 3), n_sent - 1 - ts)
        reviewed.append({
            **cand,
            "scores": scores,
            "critic_score": round(critic_score, 2),
            "trim_start": ts,
            "trim_end": te,
            "dangling": [str(x) for x in (r.get("dangling_references") or [])][:5],
            "verdict": r.get("verdict", "reject"),
            "title": (str(r.get("better_title") or "").strip() or cand["title"])[:100],
            "critic_reason": str(r.get("reason", "")).strip(),
        })
    return reviewed


def passes(c: dict[str, Any]) -> bool:
    return (
        c["verdict"] == "keep"
        and c["critic_score"] >= settings.critic_threshold
        and c["scores"]["standalone"] >= 6
        and c["scores"]["completeness"] >= 5
    )


def _clamp(v: Any, lo: int = 1, hi: int = 10) -> int:
    try:
        return max(lo, min(hi, int(v)))
    except (TypeError, ValueError):
        return lo
