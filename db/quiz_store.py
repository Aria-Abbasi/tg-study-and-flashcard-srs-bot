"""Quiz session repository: creation, resumption and completion."""

from __future__ import annotations

import sqlite3
from collections.abc import Sequence
from datetime import datetime

from db.database import Database
from db.models import Card, QuizSession, SessionItem, new_id
from time_utils import to_iso

MODES = frozenset({"free", "due", "mcq"})


class QuizStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def create_session(
        self,
        user_id: int,
        deck_id: str,
        mode: str,
        card_ids: Sequence[str],
        now: datetime,
    ) -> QuizSession:
        if mode not in MODES:
            raise ValueError(f"unknown quiz mode: {mode}")
        if not card_ids:
            raise ValueError("a quiz session needs at least one card")
        session_id = new_id()
        started_at = to_iso(now)
        try:
            async with self._database.transaction() as connection:
                await connection.execute(
                    "INSERT INTO quiz_sessions (id, user_id, deck_id, mode, started_at)"
                    " VALUES (?, ?, ?, ?, ?)",
                    (session_id, user_id, deck_id, mode, started_at),
                )
                for position, card_id in enumerate(card_ids, start=1):
                    await connection.execute(
                        "INSERT INTO session_items (session_id, card_id, position)"
                        " VALUES (?, ?, ?)",
                        (session_id, card_id, position),
                    )
        except sqlite3.IntegrityError:
            existing = await self.open_session(user_id, deck_id)
            if existing is None:
                raise
            return existing
        session = await self.get_session(session_id)
        if session is None:
            raise RuntimeError("session disappeared immediately after creation")
        return session

    async def get_session(self, session_id: str) -> QuizSession | None:
        row = await self._database.fetch_one(
            "SELECT * FROM quiz_sessions WHERE id = ?", (session_id,)
        )
        return QuizSession.from_row(row) if row is not None else None

    async def open_session(
        self, user_id: int, deck_id: str, *, mode: str | None = None
    ) -> QuizSession | None:
        sql = (
            "SELECT * FROM quiz_sessions"
            " WHERE user_id = ? AND deck_id = ? AND completed_at IS NULL"
        )
        params: list[object] = [user_id, deck_id]
        if mode is not None:
            sql += " AND mode = ?"
            params.append(mode)
        sql += " ORDER BY started_at DESC, rowid DESC LIMIT 1"
        row = await self._database.fetch_one(sql, tuple(params))
        return QuizSession.from_row(row) if row is not None else None

    async def items_with_cards(self, session_id: str) -> list[tuple[SessionItem, Card]]:
        rows = await self._database.fetch_all(
            """
            SELECT session_items.session_id AS si_session_id,
                   session_items.card_id AS si_card_id,
                   session_items.position AS si_position,
                   session_items.answered_at AS si_answered_at,
                   session_items.rating AS si_rating,
                   cards.*
            FROM session_items JOIN cards ON cards.id = session_items.card_id
            WHERE session_items.session_id = ?
            ORDER BY session_items.position
            """,
            (session_id,),
        )
        return [
            (SessionItem.from_row(row, prefix="si_"), Card.from_row(row)) for row in rows
        ]

    async def next_item(self, session_id: str) -> tuple[SessionItem, Card] | None:
        rows = await self._database.fetch_all(
            """
            SELECT session_items.session_id AS si_session_id,
                   session_items.card_id AS si_card_id,
                   session_items.position AS si_position,
                   session_items.answered_at AS si_answered_at,
                   session_items.rating AS si_rating,
                   cards.*
            FROM session_items JOIN cards ON cards.id = session_items.card_id
            WHERE session_items.session_id = ? AND session_items.answered_at IS NULL
            ORDER BY session_items.position
            LIMIT 1
            """,
            (session_id,),
        )
        if not rows:
            return None
        row = rows[0]
        return SessionItem.from_row(row, prefix="si_"), Card.from_row(row)

    async def remaining(self, session_id: str) -> int:
        row = await self._database.fetch_one(
            "SELECT COUNT(*) AS remaining FROM session_items"
            " WHERE session_id = ? AND answered_at IS NULL",
            (session_id,),
        )
        return int(row["remaining"]) if row is not None else 0

    async def complete_session(self, session_id: str, now: datetime) -> QuizSession:
        await self._database.execute_update(
            "UPDATE quiz_sessions SET completed_at = ?"
            " WHERE id = ? AND completed_at IS NULL",
            (to_iso(now), session_id),
        )
        session = await self.get_session(session_id)
        if session is None:
            raise RuntimeError("session vanished while completing")
        return session
