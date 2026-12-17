"""Step 9: final ranking = critic score + proposer virality + YouTube "most replayed" heatmap bonus."""

from __future__ import annotations

from typing import Any


def heatmap_score(start: float, end: float, heatmap: list[dict[str, Any]] | None) -> float:
    """Time-weighted mean of YouTube's most-replayed values (0..1) over the clip. 0 if unavailable."""
    if not heatmap:
        return 0.0
    total, weight = 0.0, 0.0
    for seg in heatmap:
        s, e, v = seg.get("start_time"), seg.get("end_time"), seg.get("value")
        if s is None or e is None or v is None:
            continue
        ov = min(end, e) - max(start, s)
        if ov > 0:
            total += ov * float(v)
            weight += ov
    return total / weight if weight else 0.0


def final_score(c: dict[str, Any], heatmap: list[dict[str, Any]] | None) -> float:
    heat = heatmap_score(c["start_s"], c["end_s"], heatmap)
    c["heat"] = round(heat, 3)
    # critic dominates (does it make sense?), proposer virality and real viewer replays break ties
    return round(0.75 * c["critic_score"] + 0.25 * c["virality"] + 1.5 * heat, 3)


def select(cands: list[dict[str, Any]], heatmap: list[dict[str, Any]] | None, max_clips: int) -> list[dict[str, Any]]:
    for c in cands:
        c["score"] = final_score(c, heatmap)
    chosen: list[dict[str, Any]] = []
    for c in sorted(cands, key=lambda x: -x["score"]):
        overlaps = any(
            min(c["end_s"], k["end_s"]) - max(c["start_s"], k["start_s"])
            > 0.3 * min(c["end_s"] - c["start_s"], k["end_s"] - k["start_s"])
            for k in chosen
        )
        if not overlaps:
            chosen.append(c)
        if len(chosen) >= max_clips:
            break
    return chosen
