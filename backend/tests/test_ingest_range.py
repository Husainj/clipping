import subprocess

import pytest

from app.pipeline.ingest import cut_range, fmt_clock, keyframe_at_or_before, shift_range_info


def test_shift_range_info_moves_heatmap_and_chapters():
    info = {"duration": 36000, "heatmap": [{"start_time": 0, "end_time": 100, "value": 0.1},
                                          {"start_time": 7150, "end_time": 7250, "value": 0.9},
                                          {"start_time": 9000, "end_time": 9100, "value": 0.5}],
            "chapters": [{"start_time": 7000, "end_time": 8000, "title": "Boss fight"}],
            "range": {"start": 7200, "end": 14400}}
    out = shift_range_info(info, 7198.5, 14400)
    assert out["duration"] == pytest.approx(7201.5) and out["source_duration"] == 36000
    assert out["range"]["start"] == 7198.5
    assert [round(h["start_time"], 1) for h in out["heatmap"]] == [0.0, 1801.5]
    assert out["chapters"][0]["start_time"] == 0.0 and out["chapters"][0]["end_time"] == pytest.approx(801.5)


def test_fmt_clock():
    assert fmt_clock(7200) == "2:00:00" and fmt_clock(65.4) == "0:01:05"


def test_cut_range_on_real_file(tmp_path):
    src = tmp_path / "full.mp4"
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", "testsrc=size=320x240:rate=25",
                    "-f", "lavfi", "-i", "sine=frequency=440", "-t", "30", "-c:v", "libx264", "-g", "50",
                    "-c:a", "aac", "-shortest", str(src)], check=True)
    k = keyframe_at_or_before(src, 11.0)
    assert k == pytest.approx(10.0, abs=0.05)  # keyframes every 2 s
    out = cut_range(src, tmp_path / "source.mp4", {"duration": 30, "range": {"start": 11.0, "end": 21.0}})
    assert out["range"]["start"] == pytest.approx(10.0, abs=0.05)
    dur = float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0",
                                str(tmp_path / "source.mp4")], capture_output=True, text=True).stdout)
    assert dur == pytest.approx(11.0, abs=0.2)
