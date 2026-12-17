"""Step 7: clean cut points - start/end on sentence boundaries, inside silences, minus leading filler."""

from __future__ import annotations

from typing import Any

FILLERS = {"so", "um", "uh", "umm", "uhh", "like", "and", "but", "okay", "ok", "yeah", "well", "right", "anyway", "erm", "mm", "hmm"}
PAD_START_MAX = 0.25
PAD_END_MAX = 0.40


def _norm(word: str) -> str:
    return word.lower().strip(".,!?;:\"'…-")


def snap(
    start_sentence: int,
    end_sentence: int,
    sentences: list[dict[str, Any]],
    words: list[dict[str, Any]],
) -> dict[str, Any]:
    """Return word-index range and padded timestamps for a sentence range."""
    first, last = sentences[start_sentence], sentences[end_sentence]
    w0, w1 = first["w0"], last["w1"]

    # Drop leading filler words ("So, um, yeah, ...") but never more than half the first sentence.
    limit = w0 + max(0, (first["w1"] - first["w0"] + 1) // 2)
    while w0 < limit and _norm(words[w0]["w"]) in FILLERS:
        w0 += 1

    prev_end = words[w0 - 1]["e"] if w0 > 0 else 0.0
    next_start = words[w1 + 1]["s"] if w1 + 1 < len(words) else words[w1]["e"] + 1.0

    start_t = words[w0]["s"] - min(PAD_START_MAX, max(0.0, (words[w0]["s"] - prev_end) / 2))
    end_t = words[w1]["e"] + min(PAD_END_MAX, max(0.0, (next_start - words[w1]["e"]) / 2))
    return {
        "w0": w0,
        "w1": w1,
        "start_s": round(max(0.0, start_t), 3),
        "end_s": round(end_t, 3),
        "text": " ".join(w["w"] for w in words[w0 : w1 + 1]),
    }
