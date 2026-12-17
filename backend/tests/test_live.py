import json

from app.live.asr import commit_split, drop_rejoin_repeats
from app.live.capture import pick_formats
from app.live.chat import chat_spikes, loud_moments, message_times, signal_hints
from app.live.clipper import overlap_ratio
from app.live.timeline import Timeline


def w(text, s, e):
    return {"w": text, "s": s, "e": e}


def test_commit_split_keeps_words_clear_of_the_chunk_edge():
    words = [w("one", 10.0, 10.4), w("two", 10.5, 11.0), w("three", 23.0, 23.4), w("four", 23.6, 24.6)]
    committed, commit_t = commit_split(words, chunk_start=10.0, chunk_end=25.0, guard=1.5)
    assert [x["w"] for x in committed] == ["one", "two", "three"]  # "four" ends inside the guard
    assert commit_t == 23.5  # next chunk starts before "four", so it is heard again in full


def test_commit_split_silence_and_flush():
    committed, commit_t = commit_split([], 10.0, 25.0, guard=1.5)
    assert committed == [] and commit_t == 23.5
    words = [w("a", 10.2, 10.5), w("b", 24.6, 25.0)]
    committed, commit_t = commit_split(words, 10.0, 25.0, guard=0.0)  # final flush commits everything
    assert len(committed) == 2 and commit_t == 25.0


def test_commit_split_never_stalls_on_a_huge_word():
    words = [w("hmmmmmmm", 10.1, 24.9)]
    committed, commit_t = commit_split(words, 10.0, 25.0, guard=1.5)
    assert commit_t == 23.5  # moved forward instead of restarting at 10.1 forever


def test_pick_formats_youtube_split_av_prefers_avc_under_height_cap():
    fmts = [
        {"format_id": "233", "protocol": "m3u8_native", "vcodec": "none", "acodec": None, "url": "a1"},
        {"format_id": "234", "protocol": "m3u8_native", "vcodec": "none", "acodec": None, "url": "a2"},
        {"format_id": "232", "protocol": "m3u8_native", "vcodec": "avc1.4D401F", "acodec": "none", "height": 720, "tbr": 2400, "url": "v720"},
        {"format_id": "270", "protocol": "m3u8_native", "vcodec": "avc1.640028", "acodec": "none", "height": 1080, "tbr": 4500, "url": "v1080"},
        {"format_id": "999", "protocol": "https", "vcodec": "vp9", "acodec": "none", "height": 1080, "url": "dash"},
    ]
    v, a = pick_formats(fmts, max_height=720)
    assert v["url"] == "v720" and a["url"] == "a2"
    v, a = pick_formats(fmts, max_height=1080)
    assert v["url"] == "v1080"


def test_pick_formats_muxed_stream():
    fmts = [{"format_id": "hls-720", "protocol": "m3u8", "vcodec": "avc1", "acodec": "mp4a", "height": 720, "url": "m"}]
    assert pick_formats(fmts, 1080) == (fmts[0], None)


def test_timeline_covering_and_wall_clock(tmp_path):
    tl = Timeline(tmp_path)
    tl.add("seg_000000.ts", 6.0, wall=1000.0)
    tl.add("seg_000001.ts", 6.0, wall=1006.0)
    tl.add("seg_000002.ts", 5.5, wall=1012.0)
    assert tl.end == 17.5
    assert [s.name for s in tl.covering(5.0, 13.0)] == ["seg_000000.ts", "seg_000001.ts", "seg_000002.ts"]
    assert [s.name for s in tl.covering(6.0, 12.0)] == ["seg_000001.ts"]
    assert tl.wall_to_stream(1003.0) == 9.0
    # the index survives a restart
    assert Timeline(tmp_path).end == 17.5 and Timeline(tmp_path).next_number == 3


def test_chat_message_times_skip_placeholders():
    line = json.dumps({"replayChatItemAction": {"actions": [
        {"addChatItemAction": {"item": {"liveChatPlaceholderItemRenderer": {"timestampUsec": "1"}}}},
        {"addChatItemAction": {"item": {"liveChatTextMessageRenderer": {"timestampUsec": "1794990458844883"}}}},
    ]}})
    assert message_times(line) == [1794990458.844883]
    assert message_times("not json") == []


def test_chat_spikes_find_bursts():
    times = [float(t) for t in range(0, 600, 5)]  # steady: 2 messages per 10 s
    times += [300 + i * 0.4 for i in range(20)]   # burst of 20 at 5:00
    spikes = chat_spikes(times, t0=0, t1=600)
    assert [s[0] for s in spikes] == [300.0]
    assert "chat burst at 05:00.0" in signal_hints(times, [], 0, 600)


def test_loud_moments():
    energy = [[s, -35.0] for s in range(120)]
    energy[60][1] = -18.0
    energy[61][1] = -17.0
    assert loud_moments(energy, 0, 120) == [60.0]


def test_overlap_ratio():
    assert overlap_ratio(0, 10, 5, 15) == 0.5
    assert overlap_ratio(0, 10, 20, 30) == 0.0
    assert overlap_ratio(0, 30, 10, 20) == 1.0


def test_drop_rejoin_repeats():
    before = [w(x, i, i + 0.5) for i, x in enumerate("it's to talk about trade. it's to talk about nitty-gritty things".split())]
    after = [w(x, 20 + i, 20.5 + i) for i, x in enumerate("about nitty-gritty things like lowering customs barriers".split())]
    kept = drop_rejoin_repeats(before, after)
    assert [x["w"] for x in kept] == ["like", "lowering", "customs", "barriers"]
    fresh = [w(x, 20 + i, 20.5 + i) for i, x in enumerate("completely new words here".split())]
    assert drop_rejoin_repeats(before, fresh) == fresh  # nothing repeated, nothing dropped
