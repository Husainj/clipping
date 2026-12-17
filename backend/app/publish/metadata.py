"""AI-written YouTube title, description and tags for a short video, cleaned up to YouTube's rules."""

from __future__ import annotations

import re
from typing import Any

from ..config import settings
from ..pipeline.llm import complete_json

TITLE_MAX = 100          # YouTube hard limit (characters)
DESCRIPTION_MAX = 4500   # YouTube allows 5000 bytes; leave room for the credit line
TAGS_MAX = 500           # YouTube counts tag characters + commas (+2 for tags with spaces)
MAX_HASHTAGS = 5

CATEGORIES = {
    "1": "Film & Animation", "2": "Autos & Vehicles", "10": "Music", "15": "Pets & Animals",
    "17": "Sports", "19": "Travel & Events", "20": "Gaming", "22": "People & Blogs", "23": "Comedy",
    "24": "Entertainment", "25": "News & Politics", "26": "Howto & Style", "27": "Education",
    "28": "Science & Technology", "29": "Nonprofits & Activism",
}

SYSTEM = (
    "You are a YouTube Shorts growth expert who writes titles, descriptions and tags that get "
    "clicks and searches without misleading viewers. You write like a top creator in the video's niche."
)

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "description": {"type": "string"},
        "hashtags": {"type": "array", "items": {"type": "string"}},
        "tags": {"type": "array", "items": {"type": "string"}},
        "category_id": {"type": "string", "enum": list(CATEGORIES)},
    },
    "required": ["title", "description", "hashtags", "tags", "category_id"],
}


def meta_provider() -> tuple[str | None, str | None]:
    """(provider, model) for metadata; (None, None) means "use the main LLM settings"."""
    if settings.meta_llm in ("", "same"):
        return None, None
    return settings.meta_llm, settings.meta_model or None


def _language_rule(lang: str | None) -> str:
    if settings.meta_language.lower() != "auto":
        return f"Write the title, description and hashtags in {settings.meta_language}."
    if lang in ("hi", "ur"):
        return ("The video is in Hindi/Urdu. Write in the same style as the original caption: if it uses "
                "Latin letters (Hinglish), write Hinglish; if it uses Devanagari, you may too. "
                "Tags: mix Hinglish and English search terms.")
    if lang and lang != "en":
        return f"The video's language code is '{lang}'. Write in that language; tags may mix it with English."
    return "Write in English."


def build_prompt(post: dict[str, Any], transcript: str, n_frames: int) -> str:
    duration = post.get("duration_s") or 0
    is_short = is_short_format(post)
    frames = f"You are also given {n_frames} frames from the video, in order.\n" if n_frames else ""
    return f"""Write the YouTube upload details for this {'Short' if is_short else 'video'}.

ORIGINAL TITLE: {post.get('orig_title') or '(none)'}
ORIGINAL CAPTION / DESCRIPTION: {(post.get('orig_caption') or '(none)')[:1500]}
CREATOR: {post.get('uploader') or 'unknown'}
LENGTH: {duration:.0f} seconds
{frames}WHAT IS SAID IN THE VIDEO (auto transcript, may contain errors):
{transcript[:4000] or '(no speech)'}

{_language_rule(post.get('language'))}

Rules:
- title: hook first, about 40-60 characters (never more than {TITLE_MAX}). Make people curious about the
  moment in the video, but it must be true to the video. 0-1 emoji. No hashtags in the title.
  Don't just copy the original title; improve it.
- description: 2-3 short lines that add context and invite comments (a question works well).
  Do not put hashtags or links in it.
- hashtags: 3-{MAX_HASHTAGS} relevant hashtags{' including #Shorts' if is_short else ''}, no spaces inside a hashtag.
- tags: 10-15 search phrases people would type to find this (topic, people/game/show names, niche terms),
  most important first, no '#'.
- category_id: one of {', '.join(f'{k}={v}' for k, v in CATEGORIES.items())}."""


# --------------------------------------------------------------- cleanup

def _clean_text(s: str) -> str:
    return re.sub(r"[<>]", "", s or "").strip()


def clean_title(title: str, fallback: str = "") -> str:
    t = re.sub(r"\s+", " ", _clean_text(title)).strip(" \"'")
    t = re.sub(r"(\s*#\w+)+\s*$", "", t).strip()  # hashtags belong in the description
    if not t:
        t = re.sub(r"\s+", " ", _clean_text(fallback)) or "New video"
    if len(t) > TITLE_MAX:
        cut = t[: TITLE_MAX + 1].rsplit(" ", 1)[0]
        t = (cut if len(cut) >= 40 else t[:TITLE_MAX]).rstrip(" ,.-:;")
    return t


def clean_hashtags(tags: list[str], want_shorts: bool) -> list[str]:
    out: list[str] = []
    for h in tags or []:
        h = re.sub(r"[^\w]", "", _clean_text(str(h)).lstrip("#"))
        if h and h.lower() not in {x.lower() for x in out}:
            out.append(h)
    if want_shorts:
        out = [h for h in out if h.lower() != "shorts"][: MAX_HASHTAGS - 1] + ["Shorts"]
    return ["#" + h for h in out[:MAX_HASHTAGS]]


def tags_length(tags: list[str]) -> int:
    return sum(len(t) + (2 if " " in t else 0) for t in tags) + max(len(tags) - 1, 0)


def clean_tags(tags: list[str]) -> list[str]:
    out: list[str] = []
    for t in tags or []:
        t = re.sub(r"\s+", " ", _clean_text(str(t)).replace("#", "").replace(",", " ")).strip()
        if t and len(t) <= 100 and t.lower() not in {x.lower() for x in out}:
            out.append(t)
    while out and tags_length(out) > TAGS_MAX:
        out.pop()
    return out


def compose_description(body: str, hashtags: list[str]) -> str:
    body = _clean_text(body)
    body = re.sub(r"(?m)^\s*(#\w+\s*)+$", "", body).strip()  # model sometimes adds its own hashtag line
    text = f"{body}\n\n{' '.join(hashtags)}".strip() if hashtags else body
    return text[:DESCRIPTION_MAX]


def credit_line(post: dict[str, Any]) -> str:
    """Appended at upload time when 'Credit original creator' is on."""
    if not post.get("add_credit"):
        return ""
    who = post.get("uploader")
    parts = [f"🎥 Credit: {who if str(who).startswith('@') else '@' + str(who)}" if who else "🎥 Credit: original creator"]
    if post.get("source_url"):
        parts.append(f"Original: {post['source_url']}")
    return "\n".join(parts)


def final_description(post: dict[str, Any]) -> str:
    credit = credit_line(post)
    desc = _clean_text(post.get("description") or "")
    return f"{desc}\n\n{credit}".strip() if credit else desc


def is_short_format(post: dict[str, Any]) -> bool:
    w, h, d = post.get("width") or 0, post.get("height") or 0, post.get("duration_s") or 0
    return bool(w and h and h >= w and 0 < d <= 180)


def write_metadata(post: dict[str, Any], transcript: str, frames: list[bytes]) -> dict[str, Any]:
    provider, model = meta_provider()
    use_frames = frames if (provider or settings.llm_provider) == "gemini" else []
    r = complete_json(SYSTEM, build_prompt(post, transcript, len(use_frames)), SCHEMA, retries=2,
                      provider=provider, model=model, images=use_frames)
    hashtags = clean_hashtags([str(h) for h in r.get("hashtags") or []], is_short_format(post))
    category = str(r.get("category_id") or "")
    return {
        "title": clean_title(str(r.get("title") or ""), post.get("orig_title") or ""),
        "description": compose_description(str(r.get("description") or ""), hashtags),
        "tags": clean_tags([str(t) for t in r.get("tags") or []]),
        "category_id": category if category in CATEGORIES else "24",
    }
