"""Decide how to frame a clip in 9:16, based on where the faces are.

Three layouts:
- "split":  a gameplay/screen stream with a facecam overlay. The facecam goes on top, the
            middle of the screen below, so the streamer's reactions are always visible.
- "track":  a person talking (podcast, interview, talk). The 9:16 window follows their face,
            moving with a clean cut when they move (no wobbly panning).
- "center": nothing to follow; plain center crop.

Faces are found with Apple's Vision framework (built into macOS, runs on the Neural Engine,
~10 ms per frame). On other systems, or if anything fails, we fall back to "center".

A facecam is told apart from faces in the game/video by staying in exactly the same place in
most sampled frames, while being small and away from the middle of the screen.
"""

from __future__ import annotations

import logging
import shutil
import statistics
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from ..config import settings
from .common import run_cmd

log = logging.getLogger("clipper.reframe")

ANALYSIS_W = 960
FACECAM_MAX_H = 0.17       # facecam faces are small (share of frame height)
FACECAM_MIN_SHARE = 0.5    # ...and present in at least half the sampled frames
FACECAM_MAX_JITTER = 0.35   # ...and stay put: head moves less than this x face size (std of centre)
STILL_IMAGE_JITTER = 0.002  # a face that never moves at all is a picture (poster, cover art), not a person
TRACK_MIN_H = 0.08          # a face this big is the subject of the video
TRACK_MIN_SHARE = 0.4
MIN_SHOT_S = 3.0            # don't cut the tracking window more often than this


@dataclass
class Box:
    x: float  # all normalised 0-1, origin top-left
    y: float
    w: float
    h: float

    @property
    def cx(self) -> float:
        return self.x + self.w / 2

    @property
    def cy(self) -> float:
        return self.y + self.h / 2


@dataclass
class Layout:
    kind: str                                   # "split" | "track" | "center"
    cam: Box | None = None                      # split: facecam rectangle
    shots: list[tuple[float, float]] = field(default_factory=list)  # track: (start time, centre x)
    note: str = ""


# ------------------------------------------------------------ face detection

def _vision_available() -> bool:
    try:
        import Vision  # noqa: F401
        return True
    except Exception:
        return False


def detect_faces(image_path: Path) -> list[Box]:
    import Vision
    from Foundation import NSURL

    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(str(image_path)), None)
    req = Vision.VNDetectFaceRectanglesRequest.alloc().init()
    ok, _ = handler.performRequests_error_([req], None)
    if not ok:
        return []
    out = []
    for obs in req.results() or []:
        if obs.confidence() < 0.5:
            continue
        bb = obs.boundingBox()  # normalised, origin bottom-left
        w, h = float(bb.size.width), float(bb.size.height)
        out.append(Box(float(bb.origin.x), 1.0 - float(bb.origin.y) - h, w, h))
    return out


def sample_frames(source: Path, start_s: float, duration: float, out_dir: Path) -> tuple[list[Path], float]:
    fps = max(0.5, min(2.0, 90.0 / max(duration, 1.0)))
    run_cmd([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{start_s:.3f}", "-t", f"{duration:.3f}", "-i", str(source),
        "-vf", f"fps={fps:.3f},scale={ANALYSIS_W}:-2", "-q:v", "3", str(out_dir / "f_%04d.jpg"),
    ])
    return sorted(out_dir.glob("f_*.jpg")), fps


# --------------------------------------------------------------- facecam

def _cluster(frames: list[list[Box]]) -> list[dict[str, Any]]:
    """Group face detections that sit in the same place across frames."""
    clusters: list[dict[str, Any]] = []
    for fi, faces in enumerate(frames):
        for b in faces:
            best = None
            for c in clusters:
                m = c["boxes"][-1]
                if abs(b.cx - m.cx) < 0.6 * max(b.w, m.w) and abs(b.cy - m.cy) < 0.6 * max(b.h, m.h) \
                        and 0.6 < b.h / m.h < 1.6:
                    best = c
                    break
            if best is None:
                clusters.append({"boxes": [b], "frames": {fi}})
            else:
                best["boxes"].append(b)
                best["frames"].add(fi)
    return clusters


def find_facecam(frames: list[list[Box]]) -> Box | None:
    """The one face that stays put through most of the clip: the streamer's camera."""
    n = len(frames)
    if n < 3:
        return None
    found = []
    for c in _cluster(frames):
        if len(c["frames"]) < max(3, FACECAM_MIN_SHARE * n):
            continue
        bs = c["boxes"]
        med = Box(*(statistics.median(getattr(b, k) for b in bs) for k in ("x", "y", "w", "h")))
        jitter = max(statistics.pstdev([b.cx for b in bs]) / med.w, statistics.pstdev([b.cy for b in bs]) / med.h)
        off_centre = abs(med.cx - 0.5) > 0.18 or med.cy < 0.22 or med.cy > 0.78
        if med.h <= FACECAM_MAX_H and jitter <= FACECAM_MAX_JITTER and off_centre:
            found.append((med, max(statistics.pstdev([b.cx for b in bs]), statistics.pstdev([b.cy for b in bs]))))
    if len(found) > 1:
        found = [f for f in found if f[1] >= STILL_IMAGE_JITTER]
    return found[0][0] if len(found) == 1 else None  # two live fixed faces = probably a wide shot, not a facecam


def _edge_profiles(grays: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Median (over time) horizontal/vertical gradient: overlay borders persist, game content doesn't."""
    gx = np.median(np.abs(np.diff(grays, axis=2)), axis=0)  # (H, W-1): strong at vertical lines
    gy = np.median(np.abs(np.diff(grays, axis=1)), axis=0)  # (H-1, W): strong at horizontal lines
    return gx, gy


def _best_line(strength: np.ndarray, lo: int, hi: int, fallback_edge: int | None, outward: int) -> int | None:
    """The overlay border in [lo, hi): the outermost line that is nearly as strong as the strongest.

    Taking the outermost one matters because the streamer's room is static too (shelves, neon
    signs), so lines inside the camera can be as persistent as the camera's own border.
    """
    lo, hi = max(lo, 0), min(hi, len(strength))
    if hi - lo < 3:
        return fallback_edge
    seg = strength[lo:hi]
    peak = float(seg.max())
    if peak < max(6.0, 3.0 * (float(np.median(seg)) + 1e-3)):
        return fallback_edge
    strong = np.flatnonzero(seg >= 0.6 * peak)
    return lo + int(strong[-1] if outward > 0 else strong[0])


def facecam_box(face: Box, frame_paths: list[Path]) -> Box:
    """Find the facecam overlay's rectangle around the face, from borders that stay put over time."""
    paths = frame_paths[:: max(1, len(frame_paths) // 30)]
    grays = np.stack([np.asarray(Image.open(p).convert("L"), dtype=np.float32) for p in paths])
    _, H, W = grays.shape
    gx, gy = _edge_profiles(grays)
    fx0, fx1 = face.x * W, (face.x + face.w) * W
    fy0, fy1 = face.y * H, (face.y + face.h) * H
    fw, fh = fx1 - fx0, fy1 - fy0

    def near_edge(pos: float, edge: int, reach: float) -> int | None:
        return edge if abs(pos - edge) <= reach else None

    rows = slice(int(max(0, fy0 - 0.5 * fh)), int(min(H, fy1 + 1.0 * fh)))
    col_strength = gx[rows].mean(axis=0)
    left = _best_line(col_strength, int(fx0 - 4.5 * fw), int(fx0 - 0.3 * fw), near_edge(fx0, 0, 4.5 * fw), -1)
    right = _best_line(col_strength, int(fx1 + 0.3 * fw), int(fx1 + 4.5 * fw), near_edge(fx1, W, 4.5 * fw), +1)
    if right is not None and right < W:
        right += 1  # gradient index i sits between pixel i and i+1

    cols = slice(int(left if left is not None else max(0, fx0 - fw)), int(right if right is not None else min(W, fx1 + fw)))
    row_strength = gy[:, cols].mean(axis=1)
    top = _best_line(row_strength, int(fy0 - 3.0 * fh), int(fy0 - 0.15 * fh), near_edge(fy0, 0, 3.0 * fh), -1)
    bottom = _best_line(row_strength, int(fy1 + 0.4 * fh), int(fy1 + 5.0 * fh), near_edge(fy1, H, 5.0 * fh), +1)
    if bottom is not None and bottom < H:
        bottom += 1

    # Anything not found: a generous box around the face (head and shoulders).
    x0 = left if left is not None else max(0.0, face.cx * W - 1.9 * fw)
    x1 = right if right is not None else min(float(W), face.cx * W + 1.9 * fw)
    y0 = top if top is not None else max(0.0, fy0 - 0.9 * fh)
    y1 = bottom if bottom is not None else min(float(H), fy1 + 1.6 * fh)
    # Sanity: the box must contain the face with some room, and stay a plausible camera shape.
    if not (x0 < fx0 and x1 > fx1 and y0 < fy0 and y1 > fy1) or not (0.8 < (x1 - x0) / (y1 - y0) < 2.6):
        x0, x1 = max(0.0, face.cx * W - 1.9 * fw), min(float(W), face.cx * W + 1.9 * fw)
        y0, y1 = max(0.0, fy0 - 0.9 * fh), min(float(H), fy1 + 1.6 * fh)
    return Box(x0 / W, y0 / H, (x1 - x0) / W, (y1 - y0) / H)


# -------------------------------------------------------------- tracking

def plan_shots(frames: list[list[Box]], fps: float, crop_w: float) -> list[tuple[float, float]]:
    """Window centre over time for a talking head: hold still, cut when the face leaves the middle."""
    half = crop_w / 2
    targets: list[float | None] = []
    for faces in frames:
        big = [b for b in faces if b.h >= TRACK_MIN_H]
        targets.append(max(big, key=lambda b: b.w * b.h).cx if big else None)
    known = [t for t in targets if t is not None]
    if not known:
        return []

    def clamp(c: float) -> float:
        return min(max(c, half), 1 - half)

    first = [t for t in targets[: max(1, int(2 * fps))] if t is not None] or known[:1]
    shots = [(0.0, clamp(statistics.median(first)))]
    away = 0
    for i, t in enumerate(targets):
        cur = shots[-1][1]
        if t is None or abs(t - cur) <= 0.22 * crop_w:
            away = 0
            continue
        away += 1
        ts = i / fps
        if away >= 2 and ts - shots[-1][0] >= MIN_SHOT_S:
            nxt = [x for x in targets[i : i + int(2 * fps) + 1] if x is not None]
            shots.append((round((i - 1) / fps, 2), clamp(statistics.median(nxt))))
            away = 0
    return shots


# ------------------------------------------------------------------ entry

def analyse(source: Path, start_s: float, end_s: float, src_w: int, src_h: int) -> Layout:
    mode = settings.layout
    if mode == "center" or not _vision_available():
        return Layout("center", note="face detection off" if mode == "center" else "face detection unavailable")
    tmp = Path(tempfile.mkdtemp(prefix="reframe_"))
    try:
        paths, fps = sample_frames(source, start_s, end_s - start_s, tmp)
        frames = [detect_faces(p) for p in paths]
        landscape = src_w / src_h > 1.2
        if landscape and mode in ("auto", "split"):
            face = find_facecam(frames)
            if face is not None:
                cam = facecam_box(face, paths)
                return Layout("split", cam=cam, note=f"facecam at {cam.x:.2f},{cam.y:.2f} {cam.w:.2f}x{cam.h:.2f}")
        crop_w = (src_h * 9 / 16) / src_w
        big = sum(1 for f in frames if any(b.h >= TRACK_MIN_H for b in f))
        if crop_w < 0.98 and frames and big >= TRACK_MIN_SHARE * len(frames):
            shots = plan_shots(frames, fps, crop_w)
            if shots:
                return Layout("track", shots=shots, note=f"{len(shots)} shot(s)")
        return Layout("center", note="no facecam or main face found")
    except Exception as e:  # never fail a render because of framing
        log.warning("reframe analysis failed, using center crop: %s", e)
        return Layout("center", note=f"analysis failed: {e}")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
