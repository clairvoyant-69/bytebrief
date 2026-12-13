"""ByteBrief configuration.

All values come from environment variables with sensible defaults.
The in-memory cache is process-local; a single worker process is recommended.
"""
from __future__ import annotations

import os
from pathlib import Path


def _load_dotenv() -> None:
    """Load a project ``.env`` once, without overriding real environment vars."""
    path = Path(__file__).resolve().parent.parent / ".env"
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    for line in raw.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        name, _, value = line.partition("=")
        name = name.strip()
        value = value.strip().strip('"').strip("'")
        if name and name not in os.environ:
            os.environ[name] = value


_load_dotenv()


def _int_env(name: str, default: int, minimum: int = 1) -> int:
    raw = os.environ.get(name, "")
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    if value <= 0:
        return default
    return max(minimum, value)


def _float_env(name: str, default: float, minimum: float = 0.1) -> float:
    raw = os.environ.get(name, "")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return default
    if not (value > 0):
        return default
    return max(minimum, value)


def _str_env(name: str, default: str) -> str:
    return os.environ.get(name, "").strip() or default


def _opt_env(name: str) -> str | None:
    return os.environ.get(name, "").strip() or None


def _bool_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name, "").strip().lower()
    if not raw:
        return default
    return raw not in ("0", "false", "off", "no")


class Settings:
    """Runtime configuration loaded from environment variables."""

    def __init__(self) -> None:
        self.host: str = _str_env("HOST", "127.0.0.1")
        self.port: int = _int_env("PORT", 8000)
        self.log_level: str = _str_env("LOG_LEVEL", "info").lower()
        self.refresh_interval_seconds: float = _float_env("REFRESH_INTERVAL_SECONDS", 60.0)
        self.story_limit: int = _int_env("STORY_LIMIT", 30)
        self.fetch_timeout_seconds: float = _float_env("FETCH_TIMEOUT_SECONDS", 8.0)
        self.max_workers: int = _int_env("MAX_WORKERS", 8)
        self.cache_ttl_seconds: float = _float_env("CACHE_TTL_SECONDS", 60.0)

        self.max_redirect_hops: int = _int_env("MAX_REDIRECT_HOPS", 3)
        self.max_extract_bytes: int = _int_env("MAX_EXTRACT_BYTES", 512_000)
        self.manual_refresh_cooldown_seconds: float = _float_env(
            "MANUAL_REFRESH_COOLDOWN_SECONDS", 10.0
        )
        self.manual_refresh_per_minute: int = _int_env("MANUAL_REFRESH_PER_MINUTE", 4)

        self.thumbnails_enabled: bool = _bool_env("THUMBNAILS_ENABLED", True)
        self.thumbnail_cache_ttl_seconds: float = _float_env(
            "THUMBNAIL_CACHE_TTL_SECONDS", 604_800.0  # 7 days
        )
        self.thumbnail_negative_ttl_seconds: float = _float_env(
            "THUMBNAIL_NEGATIVE_TTL_SECONDS", 21_600.0  # 6 hours
        )
        self.thumbnail_timeout_seconds: float = _float_env("THUMBNAIL_TIMEOUT_SECONDS", 3.5)
        self.thumbnail_head_bytes: int = _int_env("THUMBNAIL_HEAD_BYTES", 262_144)
        self.thumbnail_concurrency: int = _int_env("THUMBNAIL_CONCURRENCY", 4)
        self.thumbnail_max_batch: int = _int_env("THUMBNAIL_MAX_BATCH", 12)
        self.thumbnail_preview_api: str | None = _opt_env("THUMBNAIL_PREVIEW_API")
        self.thumbnail_preview_api_key: str | None = _opt_env("THUMBNAIL_PREVIEW_API_KEY")
        self.thumbnail_preview_per_minute: int = _int_env("THUMBNAIL_PREVIEW_PER_MINUTE", 6)
        self.thumbnail_proxy_template: str | None = _opt_env("THUMBNAIL_PROXY_TEMPLATE")
        self.thumbnail_overrides_file: str = _str_env(
            "THUMBNAIL_OVERRIDES_FILE", "thumbnail-overrides.json"
        )
        self.thumbnail_overrides_inline: str | None = _opt_env("THUMBNAIL_OVERRIDES")

        self.ai_enabled: bool = _bool_env("AI_ENABLED", True)
        self.ai_base_url: str = _str_env("AI_BASE_URL", "https://api.openai.com/v1")
        self.ai_api_key: str = _str_env("AI_API_KEY", "") or _str_env("OPENAI_API_KEY", "")
        self.ai_model: str = _str_env("AI_MODEL", "gpt-4o-mini")
        self.ai_timeout_seconds: float = _float_env("AI_TIMEOUT_SECONDS", 6.0)
        self.ai_fallback_base_url: str = _str_env("AI_FALLBACK_BASE_URL", "")
        self.ai_fallback_api_key: str = _str_env("AI_FALLBACK_API_KEY", "") or _str_env(
            "OPENROUTER_API_KEY", ""
        )
        self.ai_fallback_model: str = _str_env("AI_FALLBACK_MODEL", "")
        self.ai_fallback_timeout_seconds: float = _float_env(
            "AI_FALLBACK_TIMEOUT_SECONDS", 8.0
        )
        self.ai_max_body_chars: int = _int_env("AI_MAX_BODY_CHARS", 12_000)
        self.ai_min_body_chars: int = _int_env("AI_MIN_BODY_CHARS", 450)
        self.ai_cache_ttl_seconds: float = _float_env(
            "AI_CACHE_TTL_SECONDS", 2_592_000.0  # 30 days
        )
        self.summary_cache_ttl_seconds: float = _float_env(
            "SUMMARY_CACHE_TTL_SECONDS", 7_200.0  # 2 hours
        )

        self.lifecycle_max_stories: int = _int_env("LIFECYCLE_MAX_STORIES", 400)
        self.lifecycle_max_samples: int = _int_env("LIFECYCLE_MAX_SAMPLES", 96)
        self.rss_feeds: list[str] = [
            "https://hnrss.org/frontpage",
            "https://hnrss.org/newest?points=50",
        ]
        self.custom_feed_url: str | None = _opt_env("CUSTOM_FEED_URL")

    @property
    def ai_summary_configured(self) -> bool:
        """True when at least one AI provider has a URL, key and model."""
        return bool(
            self.ai_enabled
            and (
                (self.ai_base_url and self.ai_api_key and self.ai_model)
                or (
                    self.ai_fallback_base_url
                    and self.ai_fallback_api_key
                    and self.ai_fallback_model
                )
            )
        )

    @property
    def started_representation(self) -> dict:
        """Non-sensitive config summary for health/metrics endpoints."""
        return {
            "refresh_interval_seconds": self.refresh_interval_seconds,
            "story_limit": self.story_limit,
            "cache_ttl_seconds": self.cache_ttl_seconds,
            "max_workers": self.max_workers,
            "fetch_timeout_seconds": self.fetch_timeout_seconds,
            "thumbnails_enabled": self.thumbnails_enabled,
            "thumbnail_concurrency": self.thumbnail_concurrency,
            "ai_summary_configured": self.ai_summary_configured,
            "ai_model": self.ai_model if self.ai_summary_configured else None,
        }


def get_settings() -> Settings:
    return Settings()
