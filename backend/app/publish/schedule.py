"""Scheduling: YouTube publishes the video itself at `status.publishAt`, so the Mac can be off then.

The video is uploaded right away as Private with a publishAt time; YouTube flips it to Public at
that moment. Here: time formatting and "next free slot" suggestions from the daily posting times.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from ..config import settings

MIN_LEAD_S = 15 * 60          # YouTube needs publishAt in the future; leave room for the upload itself
MAX_AHEAD_S = 180 * 86400     # sanity limit for the picker
SLOT_GAP_S = 45 * 60          # a slot counts as taken if another post is scheduled this close to it


def rfc3339(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


def parse_rfc3339(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def daily_times(spec: str | None = None) -> list[tuple[int, int]]:
    out = []
    for part in (spec if spec is not None else settings.schedule_times).split(","):
        try:
            h, m = (int(x) for x in part.strip().split(":"))
            if 0 <= h < 24 and 0 <= m < 60:
                out.append((h, m))
        except ValueError:
            continue
    return sorted(set(out)) or [(18, 0)]


def next_free_slots(taken: list[float], count: int = 3, now: float | None = None,
                    spec: str | None = None) -> list[float]:
    """The next `count` daily posting times (local time) that are far enough ahead and not taken."""
    now = time.time() if now is None else now
    start = datetime.fromtimestamp(now).astimezone()  # local timezone of this Mac
    slots: list[float] = []
    for day in range(0, 60):
        d = (start + timedelta(days=day)).date()
        for h, m in daily_times(spec):
            ts = datetime(d.year, d.month, d.day, h, m).astimezone().timestamp()
            if ts < now + MIN_LEAD_S or any(abs(ts - t) < SLOT_GAP_S for t in taken):
                continue
            slots.append(ts)
            if len(slots) >= count:
                return slots
    return slots


def check_time(ts: float, now: float | None = None) -> str | None:
    """Why this publish time can't be used, or None if it's fine."""
    now = time.time() if now is None else now
    if ts < now + MIN_LEAD_S:
        return "Pick a time at least 15 minutes from now (the upload needs a moment first)."
    if ts > now + MAX_AHEAD_S:
        return "Pick a time within the next 6 months."
    return None
