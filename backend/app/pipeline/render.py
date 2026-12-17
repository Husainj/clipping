"""Step 10: render a 9:16 clip with burned-in word-by-word captions.

Framing comes from reframe.analyse(): facecam-on-top split for streams, face-following crop
for talking heads, otherwise a center crop.

The local ffmpeg build has no libass/drawtext, so captions are drawn with Pillow into
transparent PNGs and laid over the video with ffmpeg's `overlay` filter, using a concat
script that times each PNG. This works with any ffmpeg build.
"""

from __future__ import annotations

import json
import subprocess
from functools import lru_cache
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageFont

from ..config import settings
from . import reframe
from .common import run_cmd

OUT_W, OUT_H = 1080, 1920
CAP_H = 380                      # caption band height
CAP_Y = int(OUT_H * 0.66)        # top of caption band (lower-middle, clear of platform UI)
SIDE_MARGIN = 70
BASE_FONT_SIZE = 86
WHITE = (255, 255, 255, 255)
HIGHLIGHT = (255, 221, 0, 255)
STROKE = (0, 0, 0, 255)

FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Black.ttf",
    "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
    "/Library/Fonts/Arial Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
]
UNICODE_FONT_CANDIDATES = [
    "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
    "/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf",
]


def _first_existing(paths: list[str]) -> str | None:
    return next((p for p in paths if p and Path(p).exists()), None)


@lru_cache(maxsize=32)
def _font(size: int, unicode: bool) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    path = settings.caption_font or _first_existing(UNICODE_FONT_CANDIDATES if unicode else FONT_CANDIDATES)
    if path is None and not unicode:
        path = _first_existing(UNICODE_FONT_CANDIDATES)
    if path is None:
        return ImageFont.load_default(size=size)
    return ImageFont.truetype(path, size=size)


def probe_size(video: Path) -> tuple[int, int]:
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
         "stream=width,height:stream_side_data=rotation", "-of", "json", str(video)],
        capture_output=True, text=True, check=True,
    ).stdout
    stream = json.loads(out)["streams"][0]
    w, h = int(stream["width"]), int(stream["height"])
    rotation = 0
    for sd in stream.get("side_data_list", []) or []:
        rotation = int(sd.get("rotation", 0) or 0)
    if abs(rotation) in (90, 270):
        w, h = h, w
    return w, h


def _even(x: float) -> int:
    return max(2, int(x) // 2 * 2)


def center_crop_9x16(src_w: int, src_h: int) -> tuple[int, int, int, int]:
    target = 9 / 16
    if src_w / src_h > target:          # landscape / square: crop width
        cw, ch = _even(src_h * target), _even(src_h)
    else:                               # taller than 9:16: crop height
        cw, ch = _even(src_w), _even(src_w / target)
    return cw, ch, (src_w - cw) // 2, (src_h - ch) // 2


# ----------------------------------------------------------------- captions

def build_chunks(words: list[dict[str, Any]], max_words: int = 3, max_chars: int = 18) -> list[list[dict[str, Any]]]:
    chunks, cur = [], []
    for i, w in enumerate(words):
        cur.append(w)
        n_chars = sum(len(x["w"]) for x in cur) + len(cur) - 1
        nxt = words[i + 1] if i + 1 < len(words) else None
        if (
            nxt is None
            or len(cur) >= max_words
            or n_chars >= max_chars
            or w["w"].endswith((".", "?", "!", ",", "…"))
            or nxt["s"] - w["e"] > 0.6
        ):
            chunks.append(cur)
            cur = []
    return chunks


def _display(word: str, unicode: bool) -> str:
    word = word.strip().rstrip(",.;:…")
    return word if unicode else word.upper()


def _render_caption(texts: tuple[str, ...], highlight: int, unicode: bool, path: Path) -> None:
    img = Image.new("RGBA", (OUT_W, CAP_H), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    size = BASE_FONT_SIZE
    max_w = OUT_W - 2 * SIDE_MARGIN
    while True:
        font = _font(size, unicode)
        space = font.getlength(" ")
        widths = [font.getlength(t) for t in texts]
        total = sum(widths) + space * (len(texts) - 1)
        if total <= max_w or size <= 40:
            break
        size -= 6
    stroke = max(4, size // 10)
    x = (OUT_W - total) / 2
    bbox = font.getbbox("AYgj")
    y = (CAP_H - (bbox[3] - bbox[1])) / 2 - bbox[1]
    for i, (t, w) in enumerate(zip(texts, widths)):
        draw.text((x, y), t, font=font, fill=HIGHLIGHT if i == highlight else WHITE,
                  stroke_width=stroke, stroke_fill=STROKE)
        x += w + space
    img.save(path, optimize=False, compress_level=1)


def _srt_ts(t: float) -> str:
    ms = int(round(max(t, 0) * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_caption_track(words: list[dict[str, Any]], clip_start: float, duration: float, out_dir: Path) -> tuple[Path, Path]:
    """Write caption PNGs + an ffconcat timing script + an .srt. Returns (concat_path, srt_path)."""
    rel = [{"w": w["w"], "s": max(0.0, w["s"] - clip_start), "e": min(duration, w["e"] - clip_start)} for w in words]
    rel = [w for w in rel if w["e"] > 0 and w["s"] < duration]
    unicode = any(ord(ch) > 0x24F for w in rel for ch in w["w"])
    chunks = build_chunks(rel)

    cap_dir = out_dir / "captions"
    cap_dir.mkdir(exist_ok=True)
    blank = cap_dir / "blank.png"
    Image.new("RGBA", (OUT_W, CAP_H), (0, 0, 0, 0)).save(blank)

    events: list[tuple[float, float, Path]] = []
    srt_lines: list[str] = []
    for ci, chunk in enumerate(chunks):
        texts = tuple(_display(w["w"], unicode) for w in chunk)
        next_chunk_start = chunks[ci + 1][0]["s"] if ci + 1 < len(chunks) else duration
        chunk_end = min(next_chunk_start, chunk[-1]["e"] + 1.0, duration)  # hold through short pauses
        for wi, w in enumerate(chunk):
            seg_start = w["s"]
            seg_end = chunk[wi + 1]["s"] if wi + 1 < len(chunk) else chunk_end
            if seg_end - seg_start < 0.02:
                continue
            png = cap_dir / f"c{ci:04d}_{wi}.png"
            _render_caption(texts, wi, unicode, png)
            events.append((seg_start, seg_end, png))
        srt_lines.append(f"{ci + 1}\n{_srt_ts(chunk[0]['s'])} --> {_srt_ts(chunk_end)}\n{' '.join(w['w'] for w in chunk)}\n")

    lines = ["ffconcat version 1.0"]
    t = 0.0
    last = blank
    for s, e, png in events:
        if s > t + 0.01:
            lines += [f"file '{blank.name}'", f"duration {s - t:.3f}"]
            t = s
        lines += [f"file '{png.name}'", f"duration {max(e - t, 0.02):.3f}"]
        t = max(e, t + 0.02)
        last = png
    if t < duration:
        lines += [f"file '{blank.name}'", f"duration {duration - t:.3f}"]
        last = blank
    lines.append(f"file '{last.name}'")  # concat demuxer needs the final entry repeated
    concat = cap_dir / "captions.ffconcat"
    concat.write_text("\n".join(lines) + "\n")

    srt = out_dir / "captions.srt"
    srt.write_text("\n".join(srt_lines))
    return concat, srt


# ------------------------------------------------------------------- render

SPLIT_TOP_MIN, SPLIT_TOP_MAX = 600, 860  # facecam panel height range in the 1080x1920 output


def _clamp(v: float, lo: float, hi: float) -> float:
    return min(max(v, lo), hi)


def split_geometry(cam: reframe.Box, src_w: int, src_h: int) -> dict[str, int]:
    """Pixel crops for the facecam (top) and screen (bottom) panels."""
    # Shave the camera's own border/frame off the edges.
    cx0, cy0 = (cam.x + 0.02 * cam.w) * src_w, (cam.y + 0.02 * cam.h) * src_h
    cw, ch = 0.96 * cam.w * src_w, 0.96 * cam.h * src_h
    top_h = _even(_clamp(OUT_W * ch / cw, SPLIT_TOP_MIN, SPLIT_TOP_MAX))
    want = OUT_W / top_h  # crop the camera to the panel's shape, keeping its middle
    if cw / ch > want:
        cx0 += (cw - ch * want) / 2
        cw = ch * want
    else:
        cy0 += (ch - cw / want) / 2
        ch = cw / want
    bot_h = OUT_H - top_h
    gh = src_h
    gw = min(float(src_w), gh * OUT_W / bot_h)
    if gw >= src_w:
        gh = src_w * bot_h / OUT_W
    gx = (src_w - gw) / 2
    cam_l, cam_r = cam.x * src_w, (cam.x + cam.w) * src_w
    if gx < cam_r and gx + gw > cam_l:  # screen panel would repeat the facecam: slide away from it
        gx = cam_r if cam.cx < 0.5 else cam_l - gw
        gx = _clamp(gx, 0, src_w - gw)
    return {
        "top_h": top_h, "bot_h": bot_h,
        "cw": _even(cw), "ch": _even(ch), "cx": _even(cx0), "cy": _even(cy0),
        "gw": _even(gw), "gh": _even(gh), "gx": _even(gx), "gy": _even((src_h - gh) / 2),
    }


def track_x_expr(shots: list[tuple[float, float]], crop_w: int, src_w: int) -> str:
    """Piecewise-constant x for ffmpeg's crop filter: one value per shot, hard cuts between."""
    xs = [_even(_clamp(c * src_w - crop_w / 2, 0, src_w - crop_w)) for _, c in shots]
    expr = str(xs[-1])
    for (t_next, _), x in zip(reversed(shots[1:]), reversed(xs[:-1])):
        expr = f"if(lt(t,{t_next:.2f}),{x},{expr})"
    return expr


def framing_filter(layout: reframe.Layout, src_w: int, src_h: int) -> tuple[str, int]:
    """Filtergraph from [0:v] to [bg] (1080x1920), plus where the captions go."""
    scale = f"scale={OUT_W}:{OUT_H}:flags=lanczos,setsar=1,format=yuv420p[bg]"
    if layout.kind == "split" and layout.cam is not None:
        g = split_geometry(layout.cam, src_w, src_h)
        graph = (
            f"[0:v]split=2[cam][scr];"
            f"[cam]crop={g['cw']}:{g['ch']}:{g['cx']}:{g['cy']},scale={OUT_W}:{g['top_h']}:flags=lanczos,setsar=1[top];"
            f"[scr]crop={g['gw']}:{g['gh']}:{g['gx']}:{g['gy']},scale={OUT_W}:{g['bot_h']}:flags=lanczos,setsar=1[bot];"
            f"[top][bot]vstack=inputs=2,format=yuv420p[bg]"
        )
        return graph, g["top_h"] - CAP_H // 2  # captions straddle the seam between the two panels
    cw, ch, cx, cy = center_crop_9x16(src_w, src_h)
    if layout.kind == "track" and layout.shots and cw < src_w:
        return f"[0:v]crop={cw}:{ch}:x='{track_x_expr(layout.shots, cw, src_w)}':y={cy},{scale}", CAP_Y
    return f"[0:v]crop={cw}:{ch}:{cx}:{cy},{scale}", CAP_Y


def render_clip(
    source: Path,
    start_s: float,
    end_s: float,
    words: list[dict[str, Any]],
    out_dir: Path,
) -> dict[str, Any]:
    duration = end_s - start_s
    src_w, src_h = probe_size(source)
    layout = reframe.analyse(source, start_s, end_s, src_w, src_h)
    frame_graph, cap_y = framing_filter(layout, src_w, src_h)
    concat, srt = build_caption_track(words, start_s, duration, out_dir)
    out = out_dir / "clip.mp4"

    filtergraph = (
        f"{frame_graph};"
        f"[1:v]format=rgba[cap];"
        f"[bg][cap]overlay=0:{cap_y}:format=auto:eof_action=repeat,format=yuv420p[v]"
    )

    def cmd(encoder_args: list[str]) -> list[str]:
        return [
            "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
            "-ss", f"{start_s:.3f}", "-t", f"{duration:.3f}", "-i", str(source),
            "-f", "concat", "-safe", "0", "-i", str(concat),
            "-filter_complex", filtergraph,
            "-map", "[v]", "-map", "0:a?",
            *encoder_args,
            "-c:a", "aac", "-b:a", "160k",
            "-t", f"{duration:.3f}",
            "-movflags", "+faststart",
            str(out),
        ]

    hw = ["-c:v", settings.video_encoder, "-b:v", "8M", "-maxrate", "12M", "-bufsize", "16M"] \
        if "videotoolbox" in settings.video_encoder else ["-c:v", settings.video_encoder]
    sw = ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20"]
    try:
        run_cmd(cmd(hw))
    except RuntimeError:
        run_cmd(cmd(sw))

    thumb = out_dir / "thumb.jpg"
    run_cmd(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-ss", "0.5", "-i", str(out),
             "-frames:v", "1", "-q:v", "4", str(thumb)])
    return {"video": out, "srt": srt, "thumb": thumb, "layout": layout.kind}
