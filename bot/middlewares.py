"""Allowlist enforcement plus dependency injection for messages and callbacks."""

from __future__ import annotations

import logging
from typing import Any

from aiogram import BaseMiddleware
from aiogram.types import CallbackQuery, Message, TelegramObject

from bot.services import Services
from bot.texts import DENIED_TEXT

logger = logging.getLogger(__name__)


class AccessMiddleware(BaseMiddleware):
    """Reject users outside the allowlist and attach the services container."""

    def __init__(self, services: Services) -> None:
        self._services = services

    async def __call__(self, handler, event: TelegramObject, data: dict[str, Any]):
        user = data.get("event_from_user")
        if user is None or user.is_bot:
            return None
        if not self._services.settings.is_user_allowed(user.id):
            logger.info("access_denied", extra={"user_id": user.id})
            if isinstance(event, CallbackQuery):
                try:
                    await event.answer(DENIED_TEXT, show_alert=True)
                except Exception:
                    logger.warning("denied_callback_answer_failed", extra={"user_id": user.id})
            elif isinstance(event, Message):
                try:
                    await event.answer(DENIED_TEXT)
                except Exception:
                    logger.warning("denied_message_answer_failed", extra={"user_id": user.id})
            return None
        data["services"] = self._services
        return await handler(event, data)
