import os
import tempfile

os.environ.setdefault("CLIPPER_DATA_DIR", tempfile.mkdtemp())

from app.pipeline import rank, render, segment, snap  # noqa: E402


def words_from(text: str, start: float = 0.0, step: float = 0.4, pauses: dict[int, float] | None = None):
    out, t = [], start
    for i, w in enumerate(text.split()):
        t += (pauses or {}).get(i, 0.0)
        out.append({"w": w, "s": round(t, 3), "e": round(t + step * 0.8, 3)})
        t += step
    return out


def test_sentences_split_on_punctuation_and_pause():
    ws = words_from("So this is one. And here is two? Then a long pause here", pauses={8: 2.0})
    sents = segment.build_sentences(ws)
    assert [s["text"] for s in sents] == ["So this is one.", "And here is two?", "Then a long pause here"]
    assert sents[0]["w0"] == 0 and sents[-1]["w1"] == len(ws) - 1
    assert sents[1]["gap_after"] > 1.5


def test_windows_overlap_and_cover_everything():
    ws = words_from(" ".join(f"word{i}." if i % 5 == 4 else f"word{i}" for i in range(2000)))
    sents = segment.build_sentences(ws)
    wins = segment.build_windows(sents, window_s=120, overlap_s=20)
    covered = {s["i"] for w in wins for s in w}
    assert covered == {s["i"] for s in sents}
    assert len(wins) > 3
    assert wins[1][0]["i"] <= wins[0][-1]["i"]  # overlap


def test_snap_drops_leading_filler_and_pads_inside_silence():
    ws = words_from("Um so the secret to focus is simple. You remove choices.", pauses={0: 1.0})
    sents = segment.build_sentences(ws)
    r = snap.snap(0, len(sents) - 1, sents, ws)
    assert r["text"].startswith("the secret")
    assert r["start_s"] < ws[r["w0"]]["s"]
    assert r["start_s"] >= ws[r["w0"] - 1]["e"]  # never cuts into the previous word
    assert r["end_s"] >= ws[-1]["e"]


def test_heatmap_and_overlap_selection():
    heat = [{"start_time": 0, "end_time": 10, "value": 1.0}, {"start_time": 10, "end_time": 20, "value": 0.0}]
    assert rank.heatmap_score(0, 10, heat) == 1.0
    assert abs(rank.heatmap_score(5, 15, heat) - 0.5) < 1e-9
    cands = [
        {"start_s": 0, "end_s": 30, "critic_score": 8, "virality": 8},
        {"start_s": 5, "end_s": 35, "critic_score": 7, "virality": 7},   # overlaps first
        {"start_s": 100, "end_s": 130, "critic_score": 6, "virality": 6},
    ]
    chosen = rank.select(cands, None, max_clips=5)
    assert [c["start_s"] for c in chosen] == [0, 100]


def test_crop_is_even_and_9x16():
    cw, ch, cx, cy = render.center_crop_9x16(1920, 1080)
    assert (cw, ch) == (606, 1080) and cw % 2 == 0 and cx == (1920 - 606) // 2 and cy == 0
    cw, ch, _, _ = render.center_crop_9x16(1080, 1920)
    assert (cw, ch) == (1080, 1920)


def test_caption_track_timeline_is_contiguous(tmp_path):
    ws = words_from("this is a caption test, with several words. and another sentence here", start=10.0)
    concat, srt = render.build_caption_track(ws, clip_start=10.0, duration=6.0, out_dir=tmp_path)
    lines = concat.read_text().splitlines()
    total = sum(float(l.split()[1]) for l in lines if l.startswith("duration"))
    assert abs(total - 6.0) < 0.05
    assert lines[-1].startswith("file ")
    assert "-->" in srt.read_text()


def test_drop_silence_hallucinations_keeps_real_repetition():
    from app.pipeline.transcribe import drop_silence_hallucinations

    halluc = [{"w": "Reviewer", "s": 1.5, "e": 1.8}, {"w": "Reviewer", "s": 1.9, "e": 2.4},
              {"w": "Reviewer", "s": 3.0, "e": 3.3}, {"w": "So", "s": 12.2, "e": 12.5}]
    assert [w["w"] for w in drop_silence_hallucinations(halluc)] == ["So"]

    real = words_from("I said no, no, no! Then left.", start=5.0)
    assert len(drop_silence_hallucinations(real)) == len(real)
