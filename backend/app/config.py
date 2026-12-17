"""Runtime settings, read from environment variables (and an optional ../.env file)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[2]


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(ROOT_DIR / ".env")


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: Path(_env("CLIPPER_DATA_DIR", str(ROOT_DIR / "data"))))

    # Ingest
    max_video_minutes: int = int(_env("CLIPPER_MAX_VIDEO_MINUTES", "180"))
    max_download_height: int = int(_env("CLIPPER_MAX_HEIGHT", "1080"))

    # Transcription: "mlx" (Apple Silicon) or "faster-whisper" (CPU fallback)
    asr_backend: str = _env("CLIPPER_ASR_BACKEND", "mlx")
    asr_model: str = _env("CLIPPER_ASR_MODEL", "mlx-community/whisper-large-v3-turbo")
    asr_language: str | None = os.environ.get("CLIPPER_ASR_LANGUAGE") or None

    # LLM: "ollama", "gemini" or "openai_compatible" (Groq, OpenRouter, LM Studio, ...)
    llm_provider: str = _env("CLIPPER_LLM_PROVIDER", "ollama")
    llm_model: str = _env("CLIPPER_LLM_MODEL", "qwen3:14b")
    ollama_url: str = _env("OLLAMA_URL", "http://localhost:11434")
    ollama_num_ctx: int = int(_env("OLLAMA_NUM_CTX", "16384"))
    gemini_api_key: str = _env("GEMINI_API_KEY", "")
    openai_base_url: str = _env("OPENAI_COMPAT_BASE_URL", "")
    openai_api_key: str = _env("OPENAI_COMPAT_API_KEY", "")
    llm_timeout_s: float = float(_env("CLIPPER_LLM_TIMEOUT_S", "600"))

    # Clip selection
    min_clip_s: float = float(_env("CLIPPER_MIN_CLIP_S", "15"))
    max_clip_s: float = float(_env("CLIPPER_MAX_CLIP_S", "90"))
    window_minutes: float = float(_env("CLIPPER_WINDOW_MINUTES", "8"))
    max_candidates_for_critic: int = int(_env("CLIPPER_MAX_CRITIC", "30"))
    critic_threshold: float = float(_env("CLIPPER_CRITIC_THRESHOLD", "6.5"))
    default_max_clips: int = int(_env("CLIPPER_MAX_CLIPS", "10"))

    # Live streams (Phase 1c)
    live_max_hours: float = float(_env("CLIPPER_LIVE_MAX_HOURS", "4"))
    live_max_sessions: int = int(_env("CLIPPER_LIVE_MAX_SESSIONS", "2"))
    live_chunk_s: float = float(_env("CLIPPER_LIVE_CHUNK_S", "15"))
    live_auto_every_s: float = float(_env("CLIPPER_LIVE_AUTO_EVERY_S", "180"))
    live_auto_window_s: float = float(_env("CLIPPER_LIVE_AUTO_WINDOW_S", "360"))

    # Render
    video_encoder: str = _env("CLIPPER_VIDEO_ENCODER", "h264_videotoolbox")
    caption_font: str = _env("CLIPPER_CAPTION_FONT", "")
    # 9:16 framing: "auto" (facecam on top for streams, follow the face for talking heads),
    # "split" (same as auto), or "center" (plain center crop, no face detection)
    layout: str = _env("CLIPPER_LAYOUT", "auto").lower()

    # Posting to YouTube (Phase 2)
    # LLM for titles/descriptions/tags: "gemini", "groq", or "same" (= CLIPPER_LLM_PROVIDER)
    meta_llm: str = _env("CLIPPER_META_LLM", "same").lower()
    meta_model: str = _env("CLIPPER_META_MODEL", "")
    groq_api_key: str = _env("GROQ_API_KEY", "")
    # "auto" = write in the video's spoken language; or a language name, e.g. "English", "Hinglish"
    meta_language: str = _env("CLIPPER_META_LANGUAGE", "auto")
    # Browser to borrow login cookies from when Instagram requires login ("" = never)
    cookies_browser: str = _env("CLIPPER_COOKIES_BROWSER", "chrome")
    youtube_client_secret: str = _env("YOUTUBE_CLIENT_SECRET", "")
    default_privacy: str = _env("CLIPPER_DEFAULT_PRIVACY", "public").lower()
    # Daily posting times offered as "next free slot" when scheduling (your Mac's local time)
    schedule_times: str = _env("CLIPPER_SCHEDULE_TIMES", "09:00,13:00,18:00")

    @property
    def youtube_dir(self) -> Path:
        return self.data_dir / "youtube"

    @property
    def youtube_client_secret_path(self) -> Path:
        return Path(self.youtube_client_secret) if self.youtube_client_secret else self.youtube_dir / "client_secret.json"

    @property
    def posts_dir(self) -> Path:
        return self.data_dir / "posts"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "clipper.db"

    @property
    def projects_dir(self) -> Path:
        return self.data_dir / "projects"


settings = Settings()
settings.projects_dir.mkdir(parents=True, exist_ok=True)
settings.posts_dir.mkdir(parents=True, exist_ok=True)
