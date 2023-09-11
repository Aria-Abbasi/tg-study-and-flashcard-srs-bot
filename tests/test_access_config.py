"""Environment parsing and allowlist enforcement."""

from __future__ import annotations

from pathlib import Path

import pytest

from bot import keyboards as kb
from bot.texts import DENIED_TEXT
from config import Settings, SettingsError
from tests.conftest import OUTSIDER, USER, callback_update, feed, message_update

ENV = {
    "BOT_TOKEN": "123456789:token-value",
    "ALLOWED_USER_IDS": "111, 222",
    "DATABASE_PATH": "/tmp/study-env.db",
    "OPENAI_BASE_URL": "https://llm.example.test/v1",
    "OPENAI_API_KEY": "secret-key",
    "OPENAI_MODEL": "model-x",
    "REVIEW_HOUR": "7",
    "REVIEW_MINUTE": "45",
    "TZ": "Europe/Berlin",
    "MAX_CARDS_PER_DOCUMENT": "12",
    "MAX_UPLOAD_BYTES": "1024",
    "LLM_TIMEOUT_SECONDS": "12.5",
    "LLM_MAX_RETRIES": "2",
    "LOG_LEVEL": "debug",
    "LOG_JSON": "true",
}


def test_settings_from_env_parsing_and_validation(tmp_path: Path) -> None:
    environ = dict(ENV)
    environ["DATABASE_PATH"] = str(tmp_path / "env.db")
    settings = Settings.from_env(environ=environ)
    assert settings.allowed_user_ids == frozenset({111, 222})
    assert settings.database_path == tmp_path / "env.db"
    assert settings.openai_model == "model-x"
    assert settings.llm_enabled is True
    assert settings.review_hour == 7
    assert settings.review_minute == 45
    assert settings.timezone == "Europe/Berlin"
    assert settings.tzinfo.key == "Europe/Berlin"
    assert settings.max_cards_per_document == 12
    assert settings.max_upload_bytes == 1024
    assert settings.llm_timeout_seconds == pytest.approx(12.5)
    assert settings.llm_max_retries == 2
    assert settings.log_level == "DEBUG"
    assert settings.log_json is True
    assert settings.is_user_allowed(111) is True
    assert settings.is_user_allowed(999) is False
    assert settings.require_bot_token() == "123456789:token-value"

    with pytest.raises(SettingsError):
        Settings.from_env(environ={**environ, "ALLOWED_USER_IDS": ""})
    with pytest.raises(SettingsError):
        Settings.from_env(environ={**environ, "ALLOWED_USER_IDS": "111,abc"})
    with pytest.raises(SettingsError):
        Settings.from_env(environ={**environ, "REVIEW_HOUR": "25"})
    with pytest.raises(SettingsError):
        Settings.from_env(environ={**environ, "TZ": "Mars/Olympus"})
    with pytest.raises(SettingsError):
        Settings.from_env(environ={**environ, "MAX_UPLOAD_BYTES": "10"})
    with pytest.raises(SettingsError):
        Settings.from_env(environ={**environ, "BOT_TOKEN": ""}).require_bot_token()
    with pytest.raises(SettingsError):
        Settings.from_env(environ={**environ, "LOG_LEVEL": "verbose"})


async def test_access_denied_and_public_commands(dispatcher, bot, session) -> None:
    await feed(dispatcher, bot, message_update("/start", user=OUTSIDER))
    assert DENIED_TEXT in session.sent_texts()[-1]

    await feed(
        dispatcher,
        bot,
        callback_update(kb.DeckPageCB(page=0).pack(), user=OUTSIDER),
    )
    answered = session.callbacks_answered()
    assert answered and answered[-1].text == DENIED_TEXT
    assert answered[-1].show_alert is True
    assert not session.edited_texts()

    await feed(dispatcher, bot, message_update("/start", user=USER))
    assert "Study cards that remember you" in session.sent_texts()[-1]
    await feed(dispatcher, bot, message_update("/decks", user=USER))
    assert "no decks yet" in session.sent_texts()[-1].lower()
    await feed(dispatcher, bot, message_update("/due", user=USER))
    assert "nothing is due" in session.sent_texts()[-1].lower()
    await feed(dispatcher, bot, message_update("/delete", user=USER))
    assert "no decks yet" in session.sent_texts()[-1].lower()
    await feed(dispatcher, bot, message_update("/help", user=USER))
    assert "Command reference" in session.sent_texts()[-1]
    await feed(dispatcher, bot, message_update("hello bot", user=USER))
    assert "did not understand" in session.sent_texts()[-1]
    await feed(dispatcher, bot, callback_update("unknown:callback", user=USER))
    assert "expired" in (session.callbacks_answered()[-1].text or "").lower()
    await feed(dispatcher, bot, message_update("/cancel", user=USER))
    assert "nothing to cancel" in session.sent_texts()[-1].lower()
