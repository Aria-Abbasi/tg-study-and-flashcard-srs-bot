"""Deck repository: creation, pagination, browsing and deletion."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import datetime

from db.database import Database
from db.models import Card, CardSeed, Deck, new_id
from time_utils import to_iso

DECK_PAGE_SIZE = 6
CARD_PAGE_SIZE = 5


class DeckStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def create_deck(
        self,
        user_id: int,
        title: str,
        source_name: str | None,
        cards: Sequence[CardSeed],
        now: datetime,
    ) -> Deck:
        if not cards:
            raise ValueError("a deck needs at least one card")
        deck_id = new_id()
        timestamp = to_iso(now)
        async with self._database.transaction() as connection:
            await connection.execute(
                "INSERT INTO decks (id, user_id, title, source_name, card_count, created_at)"
                " VALUES (?, ?, ?, ?, ?, ?)",
                (deck_id, user_id, title.strip(), source_name, len(cards), timestamp),
            )
            for seed in cards:
                options_json = (
                    json.dumps(list(seed.options), ensure_ascii=False)
                    if seed.options is not None
                    else None
                )
                await connection.execute(
                    """
                    INSERT INTO cards (
                        id, deck_id, question, answer, explanation, options_json,
                        correct_index, kind, ease_factor, interval_days, repetitions,
                        lapses, due_at, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 2.5, 0, 0, 0, ?, ?)
                    """,
                    (
                        new_id(),
                        deck_id,
                        seed.question,
                        seed.answer,
                        seed.explanation,
                        options_json,
                        seed.correct_index,
                        seed.kind,
                        timestamp,
                        timestamp,
                    ),
                )
        deck = await self.get_deck(deck_id)
        if deck is None:
            raise RuntimeError("deck disappeared immediately after creation")
        return deck

    async def get_deck(self, deck_id: str, user_id: int | None = None) -> Deck | None:
        if user_id is None:
            row = await self._database.fetch_one("SELECT * FROM decks WHERE id = ?", (deck_id,))
        else:
            row = await self._database.fetch_one(
                "SELECT * FROM decks WHERE id = ? AND user_id = ?", (deck_id, user_id)
            )
        return Deck.from_row(row) if row is not None else None

    async def list_decks(
        self, user_id: int, *, limit: int = DECK_PAGE_SIZE, offset: int = 0
    ) -> list[Deck]:
        rows = await self._database.fetch_all(
            "SELECT * FROM decks WHERE user_id = ? ORDER BY created_at DESC, rowid DESC"
            " LIMIT ? OFFSET ?",
            (user_id, limit, offset),
        )
        return [Deck.from_row(row) for row in rows]

    async def count_decks(self, user_id: int) -> int:
        row = await self._database.fetch_one(
            "SELECT COUNT(*) AS total FROM decks WHERE user_id = ?", (user_id,)
        )
        return int(row["total"]) if row is not None else 0

    async def deck_cards(
        self,
        deck_id: str,
        *,
        limit: int = CARD_PAGE_SIZE,
        offset: int = 0,
    ) -> list[Card]:
        rows = await self._database.fetch_all(
            "SELECT * FROM cards WHERE deck_id = ? ORDER BY created_at, rowid LIMIT ? OFFSET ?",
            (deck_id, limit, offset),
        )
        return [Card.from_row(row) for row in rows]

    async def count_deck_cards(self, deck_id: str) -> int:
        row = await self._database.fetch_one(
            "SELECT COUNT(*) AS total FROM cards WHERE deck_id = ?", (deck_id,)
        )
        return int(row["total"]) if row is not None else 0

    async def delete_deck(self, deck_id: str, user_id: int) -> bool:
        deleted = await self._database.execute_update(
            "DELETE FROM decks WHERE id = ? AND user_id = ?", (deck_id, user_id)
        )
        return deleted > 0

    async def delete_card(self, deck_id: str, card_id: str, user_id: int) -> bool:
        async with self._database.transaction() as connection:
            cursor = await connection.execute(
                """
                DELETE FROM cards
                WHERE id = ? AND deck_id = ?
                  AND deck_id IN (SELECT id FROM decks WHERE user_id = ?)
                """,
                (card_id, deck_id, user_id),
            )
            if cursor.rowcount == 0:
                return False
            await connection.execute(
                "UPDATE decks SET card_count = (SELECT COUNT(*) FROM cards WHERE deck_id = ?)"
                " WHERE id = ?",
                (deck_id, deck_id),
            )
        return True

    async def due_counts(self, user_id: int, now: datetime) -> dict[str, int]:
        rows = await self._database.fetch_all(
            """
            SELECT cards.deck_id AS deck_id, COUNT(*) AS due
            FROM cards JOIN decks ON decks.id = cards.deck_id
            WHERE decks.user_id = ? AND cards.due_at <= ?
            GROUP BY cards.deck_id
            """,
            (user_id, to_iso(now)),
        )
        return {str(row["deck_id"]): int(row["due"]) for row in rows}

    async def due_decks(
        self, user_id: int, now: datetime, *, limit: int = DECK_PAGE_SIZE
    ) -> list[tuple[Deck, int]]:
        rows = await self._database.fetch_all(
            """
            SELECT decks.*, COUNT(cards.id) AS due_count
            FROM decks JOIN cards ON cards.deck_id = decks.id
            WHERE decks.user_id = ? AND cards.due_at <= ?
            GROUP BY decks.id
            HAVING due_count > 0
            ORDER BY MIN(cards.due_at), decks.created_at
            LIMIT ?
            """,
            (user_id, to_iso(now), limit),
        )
        return [(Deck.from_row(row), int(row["due_count"])) for row in rows]

    async def mastery_rows(self, user_id: int) -> list[tuple[str, str, int, int]]:
        """Return (deck_id, title, mastered cards, total cards) per deck."""

        rows = await self._database.fetch_all(
            """
            SELECT decks.id AS deck_id,
                   decks.title AS title,
                   SUM(CASE WHEN cards.interval_days >= 21 THEN 1 ELSE 0 END) AS mastered,
                   COUNT(cards.id) AS total
            FROM decks LEFT JOIN cards ON cards.deck_id = decks.id
            WHERE decks.user_id = ?
            GROUP BY decks.id
            ORDER BY decks.created_at DESC
            """,
            (user_id,),
        )
        return [
            (str(row["deck_id"]), str(row["title"]), int(row["mastered"] or 0), int(row["total"]))
            for row in rows
        ]
