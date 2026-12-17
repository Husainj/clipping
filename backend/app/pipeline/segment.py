"""Step 5: turn the word stream into sentences, and sentences into analysis windows."""

from __future__ import annotations

from typing import Any

SENTENCE_END = (".", "?", "!", "…")
PAUSE_SPLIT_S = 1.0     # a pause this long ends a sentence even without punctuation
MAX_SENTENCE_WORDS = 45


def build_sentences(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    sentences: list[dict[str, Any]] = []
    start = 0
    n = len(words)
    for i, w in enumerate(words):
        token = w["w"].rstrip("\"')]”’")
        count = i - start + 1
        gap_after = (words[i + 1]["s"] - w["e"]) if i + 1 < n else 999.0
        end_here = (
            i == n - 1
            or (token.endswith(SENTENCE_END) and count >= 3)
            or gap_after >= PAUSE_SPLIT_S
            or (count >= MAX_SENTENCE_WORDS and (token.endswith(",") or count >= MAX_SENTENCE_WORDS + 15))
        )
        if end_here:
            seg = words[start : i + 1]
            sentences.append({
                "i": len(sentences),
                "w0": start,
                "w1": i,
                "start": seg[0]["s"],
                "end": seg[-1]["e"],
                "gap_after": round(min(gap_after, 999.0), 3),
                "text": " ".join(x["w"] for x in seg),
            })
            start = i + 1
    for idx, s in enumerate(sentences):
        s["gap_before"] = sentences[idx - 1]["gap_after"] if idx > 0 else 999.0
    return sentences


def build_windows(sentences: list[dict[str, Any]], window_s: float, overlap_s: float = 60.0) -> list[list[dict[str, Any]]]:
    """Overlapping windows of sentences so a good moment on a window edge isn't lost."""
    if not sentences:
        return []
    windows: list[list[dict[str, Any]]] = []
    i = 0
    while i < len(sentences):
        w_start = sentences[i]["start"]
        j = i
        while j < len(sentences) and sentences[j]["end"] - w_start <= window_s:
            j += 1
        j = max(j, i + 1)
        windows.append(sentences[i:j])
        if j >= len(sentences):
            break
        # next window starts `overlap_s` before this one ends
        next_start_t = sentences[j - 1]["end"] - overlap_s
        k = i + 1
        while k < j and sentences[k]["start"] < next_start_t:
            k += 1
        i = max(k, i + 1)
    return windows
