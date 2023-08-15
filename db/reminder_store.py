"""Persistent once-per-day reminder ledger."""

from __future__ import annotations

from datetime import datetime

from db.database import Database
from time_utils import day_key, to_iso


class ReminderStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def claim(self, user_id: int, now: datetime) -> bool:
        """Atomically reserve the reminder slot for one user and one UTC day."""

        claimed = await self._database.execute_update(
            "INSERT INTO review_reminders (user_id, sent_on, sent_at) VALUES (?, ?, ?)"
            " ON CONFLICT (user_id, sent_on) DO NOTHING",
            (user_id, day_key(now), to_iso(now)),
        )
        return claimed > 0

    async def release(self, user_id: int, now: datetime) -> None:
        await self._database.execute_update(
            "DELETE FROM review_reminders WHERE user_id = ? AND sent_on = ?",
            (user_id, day_key(now)),
        )

    async def was_sent(self, user_id: int, now: datetime) -> bool:
        row = await self._database.fetch_one(
            "SELECT 1 AS sent FROM review_reminders WHERE user_id = ? AND sent_on = ?",
            (user_id, day_key(now)),
        )
        return row is not None
