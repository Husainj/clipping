"""Step 3: speech-to-text with word-level timestamps.

Output (transcript.json):
    {"language": "en", "duration": 1234.5,
     "words": [{"w": "Hello", "s": 0.00, "e": 0.42}, ...]}
"""

from __future__ import annotations

import wave
from typing import Any

from ..config import settings
from ..storage import ProjectStore
from .common import PipelineError, ProgressFn


def _audio_duration(path: str) -> float:
    with wave.open(path, "rb") as w:
        return w.getnframes() / float(w.getframerate())


def _clean_words(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
    words = []
    for r in raw:
        text = (r.get("word") or "").strip()
        if not text:
            continue
        s, e = float(r["start"]), float(r["end"])
        if e < s:
            e = s
        words.append({"w": text, "s": round(s, 3), "e": round(e, 3)})
    # Whisper occasionally emits out-of-order timestamps; enforce monotonicity.
    for i in range(1, len(words)):
        if words[i]["s"] < words[i - 1]["s"]:
            words[i]["s"] = words[i - 1]["e"]
            words[i]["e"] = max(words[i]["e"], words[i]["s"])
    return drop_silence_hallucinations(words)


def drop_silence_hallucinations(words: list[dict[str, Any]], min_run: int = 3, silence_s: float = 2.0) -> list[dict[str, Any]]:
    """Remove runs like "Reviewer Reviewer Reviewer" that Whisper invents next to music or silence.

    A run of >= min_run identical words counts as a hallucination only if it is bordered by
    >= silence_s of silence on at least one side, so real speech ("no, no, no!") survives.
    """
    norm = [w["w"].lower().strip(".,!?;:\"'…-") for w in words]
    keep = [True] * len(words)
    i = 0
    while i < len(words):
        j = i
        while j + 1 < len(words) and norm[j + 1] == norm[i] and norm[i]:
            j += 1
        if j - i + 1 >= min_run:
            gap_before = words[i]["s"] - words[i - 1]["e"] if i > 0 else words[i]["s"]
            gap_after = words[j + 1]["s"] - words[j]["e"] if j + 1 < len(words) else silence_s
            if gap_before >= silence_s or gap_after >= silence_s:
                for k in range(i, j + 1):
                    keep[k] = False
        i = j + 1
    return [w for w, k in zip(words, keep) if k]


def _transcribe_mlx(audio: str, language: str | None = None) -> tuple[list[dict[str, Any]], str]:
    try:
        import mlx_whisper  # type: ignore
    except ImportError as e:  # pragma: no cover
        raise PipelineError("mlx-whisper is not installed (Apple Silicon only). Set CLIPPER_ASR_BACKEND=faster-whisper.") from e
    result = mlx_whisper.transcribe(
        audio,
        path_or_hf_repo=settings.asr_model,
        word_timestamps=True,
        language=language or settings.asr_language,
        condition_on_previous_text=False,  # reduces repetition loops on long audio
        verbose=None,
    )
    raw = [w for seg in result.get("segments", []) for w in seg.get("words", [])]
    return raw, result.get("language") or "unknown"


def _transcribe_faster_whisper(audio: str, duration: float, progress: ProgressFn,
                               language: str | None = None) -> tuple[list[dict[str, Any]], str]:
    try:
        from faster_whisper import WhisperModel  # type: ignore
    except ImportError as e:  # pragma: no cover
        raise PipelineError("faster-whisper is not installed: run `uv sync --extra cpu`.") from e
    model_name = settings.asr_model
    if "/" in model_name:  # an mlx HF repo name - map to the faster-whisper equivalent
        model_name = "large-v3-turbo"
    model = WhisperModel(model_name, device="cpu", compute_type="int8")
    segments, info = model.transcribe(
        audio, word_timestamps=True, vad_filter=True, language=language or settings.asr_language,
        condition_on_previous_text=False,
    )
    raw: list[dict[str, Any]] = []
    for seg in segments:
        for w in seg.words or []:
            raw.append({"word": w.word, "start": w.start, "end": w.end})
        if duration:
            progress("Transcribing", min(seg.end / duration, 1.0))
    return raw, info.language


def transcribe_file(audio: str, progress: ProgressFn | None = None,
                    language: str | None = None) -> tuple[list[dict[str, Any]], str]:
    """Transcribe one WAV file. Returns cleaned words (times relative to the file) and the language."""
    duration = _audio_duration(audio)
    if settings.asr_backend == "mlx":
        raw, lang = _transcribe_mlx(audio, language)
    elif settings.asr_backend == "faster-whisper":
        raw, lang = _transcribe_faster_whisper(audio, duration, progress or (lambda *_: None), language)
    else:
        raise PipelineError(f"Unknown ASR backend: {settings.asr_backend}")
    return _clean_words(raw), lang


def transcribe(store: ProjectStore, progress: ProgressFn) -> dict[str, Any]:
    if store.transcript_json.exists():
        return store.read_json(store.transcript_json)

    audio = str(store.audio)
    duration = _audio_duration(audio)
    progress("Transcribing (first run downloads the speech model)", 0.0)
    words, language = transcribe_file(audio, progress)
    if len(words) < 20:
        raise PipelineError("Almost no speech was detected in this video, so there is nothing to clip.")

    data = {"language": language, "duration": duration, "words": words}
    store.write_json(store.transcript_json, data)
    return data
