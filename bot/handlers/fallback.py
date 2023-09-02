"""Catch-all handlers placed after every feature router."""

from __future__ import annotations

from aiogram import Router
from aiogram.types import CallbackQuery, Message

from bot.texts import EXPIRED_TEXT, UNKNOWN_TEXT
from bot.ui import safe_answer


async def unknown_message(message: Message) -> None:
    await message.answer(UNKNOWN_TEXT)


async def unknown_callback(callback: CallbackQuery) -> None:
    await safe_answer(callback, EXPIRED_TEXT)


def build_router() -> Router:
    router = Router()
    router.message.register(unknown_message)
    router.callback_query.register(unknown_callback)
    return router
