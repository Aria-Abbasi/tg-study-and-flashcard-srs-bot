"""Small Telegram helpers shared by handlers."""

from __future__ import annotations

import logging

from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

logger = logging.getLogger(__name__)


async def edit_message(
    message: Message,
    text: str,
    *,
    reply_markup: InlineKeyboardMarkup | None = None,
) -> None:
    """Edit in place, tolerating unchanged content and vanished messages."""

    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        detail = str(exc)
        if "message is not modified" in detail:
            return
        logger.warning("edit_message_failed", extra={"detail": detail})
        try:
            await message.answer(text, reply_markup=reply_markup)
        except TelegramAPIError:
            logger.warning("edit_fallback_failed", extra={"detail": detail})
    except TelegramAPIError:
        logger.warning("edit_message_api_error")


async def safe_answer(
    callback: CallbackQuery,
    text: str | None = None,
    *,
    show_alert: bool = False,
) -> None:
    try:
        await callback.answer(text=text, show_alert=show_alert)
    except TelegramBadRequest:
        logger.warning("callback_answer_failed", extra={"callback_id": callback.id})
