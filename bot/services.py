"""Dependency container passed to every handler through middleware."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime

from analytics.charts import ChartRenderer, DailyAccuracy, DeckMastery, build_daily_accuracy
from config import Settings
from db.card_store import CardStore
from db.deck_store import DeckStore
from db.quiz_store import QuizStore
from db.reminder_store import ReminderStore
from nlp.card_generator import CardGenerator


@dataclass(slots=True)
class Services:
    settings: Settings
    decks: DeckStore
    cards: CardStore
    quizzes: QuizStore
    reminders: ReminderStore
    generator: CardGenerator
    charts: ChartRenderer
    clock: Callable[[], datetime]
    _locks: dict[str, asyncio.Lock] = field(default_factory=dict, repr=False)

    def operation_lock(self, key: str) -> asyncio.Lock:
        """Return the per-key lock that serialises a multi-step operation."""

        lock = self._locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[key] = lock
        return lock

    def now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            raise ValueError("the injected clock must return timezone-aware datetimes")
        return value.astimezone(UTC)

    async def retention_series(self, user_id: int, *, days: int = 30) -> list[DailyAccuracy]:
        now = self.now()
        window_start = self.cards.chart_window_start(now, days)
        points = await self.cards.review_points(user_id, window_start)
        return build_daily_accuracy(points, end=now.date(), days=days)

    async def mastery_series(self, user_id: int) -> list[DeckMastery]:
        rows = await self.decks.mastery_rows(user_id)
        return [
            DeckMastery(deck_id=deck_id, title=title, mastered=mastered, total=total)
            for deck_id, title, mastered, total in rows
        ]
