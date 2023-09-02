"""Study statistics command and chart refresh callback."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta

from aiogram import Router
from aiogram.filters import Command
from aiogram.types import BufferedInputFile, CallbackQuery, Message

from bot import keyboards as kb
from bot.services import Services
from bot.texts import stats_caption, stats_text
from bot.ui import edit_message, safe_answer


@dataclass(frozen=True, slots=True)
class StatsPayload:
    text: str
    caption: str
    png: bytes


async def build_stats(services: Services, user_id: int) -> StatsPayload:
    now = services.now()
    deck_count = await services.decks.count_decks(user_id)
    card_count = await services.cards.total_cards(user_id)
    due_count = await services.cards.total_due(user_id, now)
    reviews_30 = await services.cards.reviewed_since(user_id, now - timedelta(days=30))
    daily = await services.retention_series(user_id)
    mastery = await services.mastery_series(user_id)
    window_total = sum(point.total for point in daily)
    window_correct = sum(point.correct for point in daily)
    retention_percent = (
        round(window_correct / window_total * 100) if window_total else 0
    )
    mastered = sum(row.mastered for row in mastery)
    buffer = await asyncio.to_thread(services.charts.render, daily, mastery)
    text = stats_text(
        deck_count=deck_count,
        card_count=card_count,
        due_count=due_count,
        reviews_30=reviews_30,
        retention_percent=retention_percent,
        mastered=mastered,
    )
    return StatsPayload(
        text=text,
        caption=stats_caption(retention_percent),
        png=buffer.getvalue(),
    )


async def stats_command(message: Message, services: Services) -> None:
    payload = await build_stats(services, message.from_user.id)
    await message.answer(payload.text, reply_markup=kb.stats_keyboard())
    await message.answer_photo(
        BufferedInputFile(payload.png, filename="study-stats.png"),
        caption=payload.caption,
    )


async def refresh_stats(
    callback: CallbackQuery,
    callback_data: kb.StatsCB,
    services: Services,
) -> None:
    payload = await build_stats(services, callback.from_user.id)
    await safe_answer(callback, "Refreshed")
    if not isinstance(callback.message, Message):
        return
    await edit_message(
        callback.message, payload.text, reply_markup=kb.stats_keyboard()
    )
    await callback.message.answer_photo(
        BufferedInputFile(payload.png, filename="study-stats.png"),
        caption=payload.caption,
    )


def build_router() -> Router:
    router = Router()
    router.message.register(stats_command, Command("stats"))
    router.callback_query.register(refresh_stats, kb.StatsCB.filter())
    return router
