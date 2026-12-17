"""Incremental speech-to-text for a growing recording.

Every ~15 s of new audio is transcribed as a chunk. A word that ends near the edge of a chunk
may be cut in half, so only words that end at least GUARD_S before the edge are "committed";
the next chunk starts right after the last committed word and re-hears the rest.
"""

from __future__ import annotations

import logging
import threading
import wave
from pathlib import Path
from typing import Any

import numpy as np

from ..config import settings
from ..pipeline.transcribe import transcribe_file
from ..storage import ProjectStore
from .timeline import Timeline

log = logging.getLogger("clipper.live")

GUARD_S = 1.5
CHUNK_MAX_S = 45.0
SILENCE_DBFS = -55.0
# Whisper's favourite inventions for music or silence; dropped when they are a chunk's only output.
HALLUCINATIONS = {
    "thank you.", "thank you", "thanks for watching!", "thanks for watching.", "thank you for watching.",
    "thank you for watching!", "you", "bye.", "bye!", "please subscribe.", "subtitles by the amara.org community",
}

_asr_lock = threading.Lock()  # one GPU: transcribe one chunk at a time across all sessions


def commit_split(words: list[dict[str, Any]], chunk_start: float, chunk_end: float, guard: float) -> tuple[list[dict[str, Any]], float]:
    """Split chunk words (already on the stream clock) into committed words and the new commit time."""
    cutoff = chunk_end - guard
    committed = [w for w in words if w["e"] <= cutoff]
    pending = [w for w in words if w["e"] > cutoff]
    commit_t = min(cutoff, pending[0]["s"]) if pending else cutoff
    if committed:
        commit_t = max(commit_t, committed[-1]["e"])
    if commit_t < chunk_start + 2.0:
        # A single implausibly long "word" straddles the edge: don't stall on it.
        committed, commit_t = [w for w in words if w["e"] <= cutoff], cutoff
    return committed, commit_t


def _norm(word: str) -> str:
    return word.lower().strip(".,!?;:\"'…-")


def drop_rejoin_repeats(before: list[dict[str, Any]], after: list[dict[str, Any]],
                        max_shift: int = 12, min_k: int = 3) -> list[dict[str, Any]]:
    """After a reconnect the recording may replay a few seconds. If the words right after the join
    repeat the words right before it, drop the repeat."""
    b = [_norm(w["w"]) for w in before[-40:]]
    a = [_norm(w["w"]) for w in after[:60]]
    for k in range(min(len(b), len(a), 30), min_k - 1, -1):
        tail = b[-k:]
        for j in range(0, min(max_shift, len(a) - k) + 1):
            if a[j : j + k] == tail:
                return after[j + k :]
    return after


def loudness_per_second(wav_path: Path) -> list[float]:
    """dBFS of each whole second of a 16 kHz mono WAV."""
    with wave.open(str(wav_path), "rb") as w:
        rate = w.getframerate()
        data = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    out = []
    for i in range(0, len(data) - rate + 1, rate):
        rms = float(np.sqrt(np.mean(data[i : i + rate] ** 2)) + 1e-9)
        out.append(round(20 * np.log10(rms), 1))
    return out


class LiveTranscriber:
    def __init__(self, store: ProjectStore, timeline: Timeline):
        self.store = store
        self.timeline = timeline
        self.path = store.live_transcript_json
        self.words: list[dict[str, Any]] = []
        self.energy: list[list[float]] = []  # [stream second, dBFS]
        self.language: str | None = settings.asr_language
        self.commit_t = 0.0
        if self.path.exists():
            data = store.read_json(self.path)
            self.words = data.get("words", [])
            self.energy = data.get("energy", [])
            self.language = data.get("language") or self.language
            self.commit_t = float(data.get("commit_t", 0.0))
        self._lock = threading.Lock()

    def snapshot(self) -> tuple[list[dict[str, Any]], float]:
        with self._lock:
            return list(self.words), self.commit_t

    def step(self, flush: bool = False) -> bool:
        """Transcribe the next chunk if enough new audio exists. Returns True if work was done."""
        t0 = self.commit_t
        available = self.timeline.end - t0
        if available < (0.5 if flush else settings.live_chunk_s):
            return False
        t1 = t0 + min(available, CHUNK_MAX_S)
        at_end = t1 >= self.timeline.end - 0.01
        guard = 0.0 if (flush and at_end) else GUARD_S

        wav = self.store.live_dir / "chunk.wav"
        self.timeline.extract_audio(t0, t1, wav)
        loud = loudness_per_second(wav)
        words: list[dict[str, Any]] = []
        if loud and max(loud) > SILENCE_DBFS:
            with _asr_lock:
                raw, lang = transcribe_file(str(wav), language=self.language)
            if self.language is None and len(raw) >= 20 and lang and lang != "unknown":
                self.language = lang  # lock the language once we have a confident sample
                log.info("live transcript language: %s", lang)
            text = " ".join(w["w"] for w in raw).strip().lower()
            if text not in HALLUCINATIONS:
                words = [{"w": w["w"], "s": round(w["s"] + t0, 3), "e": round(w["e"] + t0, 3)} for w in raw]
        for join in self.timeline.joins:
            if t0 <= join < t1 and words:
                before = self.words + [w for w in words if w["s"] < join]
                after = drop_rejoin_repeats(before, [w for w in words if w["s"] >= join])
                words = [w for w in words if w["s"] < join] + after
        committed, new_commit = commit_split(words, t0, t1, guard)

        with self._lock:
            self.words.extend(committed)
            last_e = int(self.energy[-1][0]) if self.energy else -1
            for i, db in enumerate(loud):
                sec = int(t0) + i
                if sec > last_e and sec < new_commit:
                    self.energy.append([sec, db])
            self.commit_t = new_commit
            self.store.write_json(self.path, {"language": self.language, "commit_t": self.commit_t,
                                              "words": self.words, "energy": self.energy})
        wav.unlink(missing_ok=True)
        return True
