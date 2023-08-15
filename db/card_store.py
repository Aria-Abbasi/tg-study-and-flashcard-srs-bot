"""Card repository: due queries, review persistence and history."""

from __future__ import annotations

from datetime import datetime, timedelta

from db.database import Database
from db.models import Card, Deck, Review
from srs.sm2_engine import SrsOutcome
from time_utils import day_start, parse_iso, to_iso


class ReviewConflictError(RuntimeError):
    """Raised when a session item was already answered by another callback."""


class CardStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def get_card(self, card_id: str) -> Card | None:
        row = await self._database.fetch_one("SELECT * FROM cards WHERE id = ?", (card_id,))
        return Card.from_row(row) if row is not None else None

    async def due_cards(
        self,
        user_id: int,
        now: datetime,
        *,
        deck_id: str | None = None,
        limit: int = 200,
    ) -> list[Card]:
        params: list[object] = [user_id, to_iso(now)]
        deck_clause = ""
        if deck_id is not None:
            deck_clause = " AND cards.deck_id = ?"
            params.append(deck_id)
        params.append(limit)
        rows = await self._database.fetch_all(
            f"""
            SELECT cards.* FROM cards JOIN decks ON decks.id = cards.deck_id
            WHERE decks.user_id = ? AND cards.due_at <= ?{deck_clause}
            ORDER BY cards.due_at, cards.created_at, cards.rowid
            LIMIT ?
            """,
            tuple(params),
        )
        return [Card.from_row(row) for row in rows]

    async def practice_cards(
        self, user_id: int, deck_id: str, *, limit: int = 200
    ) -> list[Card]:
        rows = await self._database.fetch_all(
            """
            SELECT cards.* FROM cards JOIN decks ON decks.id = cards.deck_id
            WHERE decks.user_id = ? AND cards.deck_id = ?
            ORDER BY cards.created_at, cards.rowid
            LIMIT ?
            """,
            (user_id, deck_id, limit),
        )
        return [Card.from_row(row) for row in rows]

    async def mcq_cards(self, user_id: int, deck_id: str, *, limit: int = 200) -> list[Card]:
        rows = await self._database.fetch_all(
            """
            SELECT cards.* FROM cards JOIN decks ON decks.id = cards.deck_id
            WHERE decks.user_id = ? AND cards.deck_id = ? AND cards.kind = 'mcq'
            ORDER BY cards.due_at, cards.created_at, cards.rowid
            LIMIT ?
            """,
            (user_id, deck_id, limit),
        )
        return [Card.from_row(row) for row in rows]

    async def due_by_user(
        self, now: datetime
    ) -> dict[int, list[tuple[Deck, int]]]:
        """Group due decks by user id, earliest due first, for reminder fan-out."""

        rows = await self._database.fetch_all(
            """
            SELECT decks.*, COUNT(cards.id) AS due_count,
                   MIN(cards.due_at) AS first_due
            FROM decks JOIN cards ON cards.deck_id = decks.id
            WHERE cards.due_at <= ?
            GROUP BY decks.id
            ORDER BY decks.user_id, first_due
            """,
            (to_iso(now),),
        )
        grouped: dict[int, list[tuple[Deck, int]]] = {}
        for row in rows:
            deck = Deck.from_row(row)
            grouped.setdefault(deck.user_id, []).append(
                (deck, int(row["due_count"]))
            )
        return grouped

    async def total_due(self, user_id: int, now: datetime) -> int:
        row = await self._database.fetch_one(
            """
            SELECT COUNT(*) AS due FROM cards JOIN decks ON decks.id = cards.deck_id
            WHERE decks.user_id = ? AND cards.due_at <= ?
            """,
            (user_id, to_iso(now)),
        )
        return int(row["due"]) if row is not None else 0

    async def total_cards(self, user_id: int) -> int:
        row = await self._database.fetch_one(
            "SELECT COUNT(*) AS total FROM cards JOIN decks ON decks.id = cards.deck_id"
            " WHERE decks.user_id = ?",
            (user_id,),
        )
        return int(row["total"]) if row is not None else 0

    async def record_review(
        self,
        card: Card,
        outcome: SrsOutcome,
        rating: int,
        now: datetime,
        *,
        session_id: str | None = None,
        correct: bool = False,
    ) -> Review:
        """Persist a rating atomically: card state, review row and session counters."""

        reviewed_at = to_iso(now)
        async with self._database.transaction() as connection:
            if session_id is not None:
                guard = await connection.execute(
                    "UPDATE session_items SET answered_at = ?, rating = ?"
                    " WHERE session_id = ? AND card_id = ? AND answered_at IS NULL",
                    (reviewed_at, rating, session_id, card.id),
                )
                if guard.rowcount == 0:
                    raise ReviewConflictError(
                        "this card was already answered in the session"
                    )
            await connection.execute(
                """
                UPDATE cards SET ease_factor = ?, interval_days = ?, repetitions = ?,
                    lapses = ?, due_at = ?, last_reviewed_at = ?
                WHERE id = ?
                """,
                (
                    outcome.ease_factor,
                    outcome.interval_days,
                    outcome.repetitions,
                    outcome.lapses,
                    to_iso(outcome.due_at),
                    reviewed_at,
                    card.id,
                ),
            )
            cursor = await connection.execute(
                """
                INSERT INTO reviews (
                    card_id, rating, reviewed_at, prev_interval, next_interval,
                    prev_ease, next_ease
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    card.id,
                    rating,
                    reviewed_at,
                    outcome.previous.interval_days,
                    outcome.interval_days,
                    outcome.previous.ease_factor,
                    outcome.ease_factor,
                ),
            )
            review_id = int(cursor.lastrowid or 0)
            if session_id is not None:
                await connection.execute(
                    "UPDATE quiz_sessions SET answered = answered + 1,"
                    " correct = correct + ? WHERE id = ?",
                    (1 if correct else 0, session_id),
                )
        row = await self._database.fetch_one("SELECT * FROM reviews WHERE id = ?", (review_id,))
        if row is None:
            raise RuntimeError("review row vanished after insert")
        return Review.from_row(row)

    async def review_points(
        self, user_id: int, since: datetime
    ) -> list[tuple[datetime, int]]:
        """Ratings with timestamps for the retention chart."""

        rows = await self._database.fetch_all(
            """
            SELECT reviews.reviewed_at AS reviewed_at, reviews.rating AS rating
            FROM reviews
            JOIN cards ON cards.id = reviews.card_id
            JOIN decks ON decks.id = cards.deck_id
            WHERE decks.user_id = ? AND reviews.reviewed_at >= ?
            ORDER BY reviews.reviewed_at
            """,
            (user_id, to_iso(since)),
        )
        return [(parse_iso(row["reviewed_at"]), int(row["rating"])) for row in rows]

    async def reviewed_since(self, user_id: int, since: datetime) -> int:
        row = await self._database.fetch_one(
            """
            SELECT COUNT(*) AS total FROM reviews
            JOIN cards ON cards.id = reviews.card_id
            JOIN decks ON decks.id = cards.deck_id
            WHERE decks.user_id = ? AND reviews.reviewed_at >= ?
            """,
            (user_id, to_iso(since)),
        )
        return int(row["total"]) if row is not None else 0

    @staticmethod
    def chart_window_start(now: datetime, days: int = 30) -> datetime:
        return day_start(now) - timedelta(days=days - 1)
