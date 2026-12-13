"""Application configuration loaded dynamically from SecretsManager and env settings."""

from __future__ import annotations

import os
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

try:
    from .secrets_manager import SecretsManager
except ImportError:
    from secrets_manager import SecretsManager


def _parse_int_set(raw: str) -> frozenset[int]:
    ids: set[int] = set()
    for part in raw.split(","):
        cleaned = part.strip()
        if cleaned:
            ids.add(int(cleaned))
    return frozenset(ids)


def resolve_webapp_url() -> str:
    """Return the current WEBAPP_URL (env first, then the .webapp_url file).

    Функция читает файл каждый раз, поэтому перезапуск туннеля подхватывается
    без перезапуска бота: `/link` всегда строит актуальный адрес.
    """
    env_value = os.getenv("WEBAPP_URL")
    if env_value and env_value.strip():
        return env_value.strip().rstrip("/")
    # Удобно для туннелей: tunnel.sh записывает публичный адрес в этот файл,
    # и боту не нужно каждый раз передавать переменную окружения вручную.
    url_file = Path(__file__).with_name(".webapp_url")
    try:
        file_value = url_file.read_text(encoding="utf-8").strip()
    except OSError:
        file_value = ""
    return (file_value or "http://localhost:8501").rstrip("/")


# Совместимость со старым именем.
_resolve_webapp_url = resolve_webapp_url


@dataclass(frozen=True)
class AppConfig:
    """Immutable configuration container without hardcoded secrets."""

    # Secrets (from SecretsManager)
    bot_token: str
    supabase_url: str
    supabase_key: str
    encryption_master_key: str
    webapp_token_secret: str

    # Supabase
    supabase_bucket: str = "voice-notes"

    # STT (faster-whisper on i5-12450H CPU keeps 6GB VRAM free for Gemma 4)
    stt_engine: str = "faster-whisper"
    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_language: str = "ru"

    # LLM (Ollama + Gemma 4 E2B tuned for RTX 3050 6GB VRAM)
    llm_model: str = "gemma4:e2b"
    llm_num_ctx: int = 4096
    llm_temperature: float = 0.1
    llm_keep_alive: str = "5m"

    # Local RAG
    local_vector_db_path: str = "data/rag_index.sqlite3"
    ollama_embed_model: str = "bge-m3"

    # Processing & Limits
    max_chars_per_chunk: int = 3500
    max_audio_duration_sec: int = 1800
    temp_dir: str = "temp_audio"
    data_dir: str = "data"

    # Access control & Rate limiting (empty allowed_user_ids => public mode)
    allowed_user_ids: frozenset[int] = frozenset()
    rate_limit_max_requests: int = 10
    rate_limit_window_sec: int = 60

    # Web UI
    webapp_url: str = "http://localhost:8501"
    webapp_token_ttl_sec: int = 86400
    allow_insecure_dev_login: bool = False


def load_config(
    secrets_manager: SecretsManager | None = None,
    *,
    require_bot_token: bool = True,
) -> AppConfig:
    """Load application configuration and secrets, ensuring local work dirs exist."""
    sm = secrets_manager or SecretsManager()
    temp_dir = os.getenv("TEMP_DIR", "temp_audio")
    data_dir = os.getenv("DATA_DIR", "data")
    os.makedirs(temp_dir, exist_ok=True)
    os.makedirs(data_dir, exist_ok=True)

    bot_token = sm.get_secret("BOT_TOKEN", required=require_bot_token, default="") or ""
    supabase_url = sm.get_secret("SUPABASE_URL", required=True) or ""
    supabase_key = sm.get_secret("SUPABASE_KEY", required=True) or ""
    encryption_master_key = sm.get_secret("ENCRYPTION_MASTER_KEY", required=True) or ""
    webapp_token_secret = sm.get_secret("WEBAPP_TOKEN_SECRET", required=True) or ""

    return AppConfig(
        bot_token=bot_token,
        supabase_url=supabase_url,
        supabase_key=supabase_key,
        encryption_master_key=encryption_master_key,
        webapp_token_secret=webapp_token_secret,
        supabase_bucket=os.getenv("SUPABASE_BUCKET", "voice-notes"),
        stt_engine=os.getenv("STT_ENGINE", "faster-whisper"),
        whisper_model=os.getenv("WHISPER_MODEL", "small"),
        whisper_device=os.getenv("WHISPER_DEVICE", "cpu"),
        whisper_compute_type=os.getenv("WHISPER_COMPUTE_TYPE", "int8"),
        whisper_language=os.getenv("WHISPER_LANGUAGE", "ru"),
        llm_model=os.getenv("LLM_MODEL", "gemma4:e2b"),
        llm_num_ctx=int(os.getenv("LLM_NUM_CTX", "4096")),
        llm_temperature=float(os.getenv("LLM_TEMPERATURE", "0.1")),
        llm_keep_alive=os.getenv("LLM_KEEP_ALIVE", "5m"),
        local_vector_db_path=os.getenv(
            "LOCAL_VECTOR_DB_PATH", os.path.join(data_dir, "rag_index.sqlite3")
        ),
        ollama_embed_model=os.getenv("OLLAMA_EMBED_MODEL", "bge-m3"),
        max_chars_per_chunk=int(os.getenv("MAX_CHARS_PER_CHUNK", "3500")),
        max_audio_duration_sec=int(os.getenv("MAX_AUDIO_DURATION_SEC", "1800")),
        temp_dir=temp_dir,
        data_dir=data_dir,
        allowed_user_ids=_parse_int_set(os.getenv("ALLOWED_USER_IDS", "")),
        rate_limit_max_requests=int(os.getenv("RATE_LIMIT_MAX_REQUESTS", "10")),
        rate_limit_window_sec=int(os.getenv("RATE_LIMIT_WINDOW_SEC", "60")),
        webapp_url=resolve_webapp_url(),
        webapp_token_ttl_sec=int(os.getenv("WEBAPP_TOKEN_TTL_SEC", "86400")),
        allow_insecure_dev_login=os.getenv("ALLOW_INSECURE_DEV_LOGIN", "0") == "1",
    )


@lru_cache(maxsize=2)
def get_config(*, require_bot_token: bool = True) -> AppConfig:
    """Return cached AppConfig instance."""
    return load_config(require_bot_token=require_bot_token)
