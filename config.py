"""Application settings read from the environment.

This module is the only place in the code base that touches `os.environ`.
Everything else receives a :class:`Settings` instance through the services
container, which keeps configuration deterministic in tests and containers.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from dotenv import load_dotenv

DEFAULT_DATABASE_PATH = "/data/study.db"
DEFAULT_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL = "gpt-4o-mini"

LOG_LEVELS = frozenset({"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"})
TRUE_VALUES = frozenset({"1", "true", "yes", "on"})
FALSE_VALUES = frozenset({"0", "false", "no", "off", ""})


class SettingsError(RuntimeError):
    """Raised when the environment cannot be turned into valid settings."""


def _parse_allowed_ids(raw: str) -> frozenset[int]:
    entries = [part.strip() for part in raw.split(",") if part.strip()]
    if not entries:
        raise SettingsError(
            "ALLOWED_USER_IDS is empty; provide at least one numeric Telegram user id"
        )
    user_ids: set[int] = set()
    for entry in entries:
        try:
            user_id = int(entry)
        except ValueError:
            raise SettingsError(
                f"ALLOWED_USER_IDS contains a non-numeric entry: {entry!r}"
            ) from None
        if user_id <= 0:
            raise SettingsError(f"ALLOWED_USER_IDS contains a non-positive entry: {entry!r}")
        user_ids.add(user_id)
    return frozenset(user_ids)


def _read_int(
    environ: Mapping[str, str],
    name: str,
    default: int,
    *,
    minimum: int,
    maximum: int,
) -> int:
    raw = environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = int(raw)
    except ValueError:
        raise SettingsError(f"{name} must be an integer, got {raw!r}") from None
    if not minimum <= value <= maximum:
        raise SettingsError(f"{name} must be between {minimum} and {maximum}, got {value}")
    return value


def _read_float(
    environ: Mapping[str, str],
    name: str,
    default: float,
    *,
    minimum: float,
    maximum: float,
) -> float:
    raw = environ.get(name, "").strip()
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise SettingsError(f"{name} must be a number, got {raw!r}") from None
    if not minimum <= value <= maximum:
        raise SettingsError(f"{name} must be between {minimum} and {maximum}, got {value}")
    return value


def _read_bool(environ: Mapping[str, str], name: str, default: bool) -> bool:
    raw = environ.get(name, "").strip().lower()
    if raw in TRUE_VALUES:
        return True
    if raw in FALSE_VALUES:
        return default if raw == "" else False
    raise SettingsError(f"{name} must be a boolean flag, got {raw!r}")


@dataclass(frozen=True, slots=True)
class Settings:
    """Validated runtime configuration."""

    bot_token: str
    allowed_user_ids: frozenset[int]
    database_path: Path
    openai_base_url: str = DEFAULT_BASE_URL
    openai_api_key: str = ""
    openai_model: str = DEFAULT_MODEL
    review_hour: int = 9
    review_minute: int = 0
    timezone: str = "UTC"
    max_cards_per_document: int = 20
    max_upload_bytes: int = 2_097_152
    llm_timeout_seconds: float = 60.0
    llm_max_retries: int = 3
    log_level: str = "INFO"
    log_json: bool = False
    environment: str = "production"

    def __post_init__(self) -> None:
        if not self.allowed_user_ids:
            raise SettingsError("ALLOWED_USER_IDS must contain at least one user id")
        if any(user_id <= 0 for user_id in self.allowed_user_ids):
            raise SettingsError("ALLOWED_USER_IDS must only contain positive integers")
        if not str(self.database_path).strip() or str(self.database_path) == ".":
            raise SettingsError("DATABASE_PATH must name a database file")
        if not 0 <= self.review_hour <= 23:
            raise SettingsError("REVIEW_HOUR must be between 0 and 23")
        if not 0 <= self.review_minute <= 59:
            raise SettingsError("REVIEW_MINUTE must be between 0 and 59")
        if not 1 <= self.max_cards_per_document <= 50:
            raise SettingsError("MAX_CARDS_PER_DOCUMENT must be between 1 and 50")
        if not 1_024 <= self.max_upload_bytes <= 20_971_520:
            raise SettingsError("MAX_UPLOAD_BYTES must be between 1024 and 20971520")
        if not 1.0 <= self.llm_timeout_seconds <= 600.0:
            raise SettingsError("LLM_TIMEOUT_SECONDS must be between 1 and 600")
        if not 1 <= self.llm_max_retries <= 10:
            raise SettingsError("LLM_MAX_RETRIES must be between 1 and 10")
        if self.log_level.upper() not in LOG_LEVELS:
            raise SettingsError(f"LOG_LEVEL must be one of {sorted(LOG_LEVELS)}")
        if self.openai_api_key:
            parsed = urlparse(self.openai_base_url)
            if parsed.scheme not in {"http", "https"} or not parsed.netloc:
                raise SettingsError("OPENAI_BASE_URL must be an absolute http(s) URL")
        if not self.openai_model.strip():
            raise SettingsError("OPENAI_MODEL must not be empty")
        try:
            ZoneInfo(self.timezone)
        except ZoneInfoNotFoundError:
            raise SettingsError(f"TZ is not a known IANA time zone: {self.timezone!r}") from None

    @property
    def tzinfo(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def llm_enabled(self) -> bool:
        return bool(self.openai_api_key.strip())

    def require_bot_token(self) -> str:
        token = self.bot_token.strip()
        if not token:
            raise SettingsError(
                "BOT_TOKEN is not set; create a bot with @BotFather and export the token"
            )
        if ":" not in token:
            raise SettingsError("BOT_TOKEN does not look like a Telegram bot token")
        return token

    def is_user_allowed(self, user_id: int) -> bool:
        return user_id in self.allowed_user_ids

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> Settings:
        """Build settings from a mapping, or from the process environment plus `.env`."""

        if environ is None:
            load_dotenv(override=False)
            environ = os.environ
        token = environ.get("BOT_TOKEN", "").strip()
        allowed = _parse_allowed_ids(environ.get("ALLOWED_USER_IDS", ""))
        database_path = Path(environ.get("DATABASE_PATH", DEFAULT_DATABASE_PATH).strip())
        base_url = environ.get("OPENAI_BASE_URL", DEFAULT_BASE_URL).strip() or DEFAULT_BASE_URL
        api_key = environ.get("OPENAI_API_KEY", "").strip()
        model = environ.get("OPENAI_MODEL", DEFAULT_MODEL).strip() or DEFAULT_MODEL
        return cls(
            bot_token=token,
            allowed_user_ids=allowed,
            database_path=database_path,
            openai_base_url=base_url,
            openai_api_key=api_key,
            openai_model=model,
            review_hour=_read_int(environ, "REVIEW_HOUR", 9, minimum=0, maximum=23),
            review_minute=_read_int(environ, "REVIEW_MINUTE", 0, minimum=0, maximum=59),
            timezone=environ.get("TZ", "UTC").strip() or "UTC",
            max_cards_per_document=_read_int(
                environ, "MAX_CARDS_PER_DOCUMENT", 20, minimum=1, maximum=50
            ),
            max_upload_bytes=_read_int(
                environ, "MAX_UPLOAD_BYTES", 2_097_152, minimum=1_024, maximum=20_971_520
            ),
            llm_timeout_seconds=_read_float(
                environ, "LLM_TIMEOUT_SECONDS", 60.0, minimum=1.0, maximum=600.0
            ),
            llm_max_retries=_read_int(environ, "LLM_MAX_RETRIES", 3, minimum=1, maximum=10),
            log_level=environ.get("LOG_LEVEL", "INFO").strip().upper() or "INFO",
            log_json=_read_bool(environ, "LOG_JSON", False),
            environment=environ.get("ENVIRONMENT", "production").strip() or "production",
        )
