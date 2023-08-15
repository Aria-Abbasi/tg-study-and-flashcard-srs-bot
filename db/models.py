"""Typed rows for decks, cards, reviews and quiz sessions."""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import aiosqlite

from srs.sm2_engine import SrsState
from time_utils import parse_iso


def new_id() -> str:
    return uuid.uuid4().hex


@dataclass(frozen=True, slots=True)
class CardSeed:
    """Incoming generated card used when a deck is created."""

    question: str
    answer: str
    explanation: str
    kind: str
    options: tuple[str, ...] | None = None
    correct_index: int | None = None


@dataclass(frozen=True, slots=True)
class Deck:
    id: str
    user_id: int
    title: str
    source_name: str | None
    card_count: int
    created_at: datetime

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> Deck:
        return cls(
            id=str(row["id"]),
            user_id=int(row["user_id"]),
            title=str(row["title"]),
            source_name=row["source_name"],
            card_count=int(row["card_count"]),
            created_at=parse_iso(row["created_at"]),
        )


@dataclass(frozen=True, slots=True)
class Card:
    id: str
    deck_id: str
    question: str
    answer: str
    explanation: str
    options: tuple[str, ...]
    correct_index: int | None
    kind: str
    ease_factor: float
    interval_days: int
    repetitions: int
    lapses: int
    due_at: datetime
    created_at: datetime
    last_reviewed_at: datetime | None

    @property
    def is_mcq(self) -> bool:
        return self.kind == "mcq" and len(self.options) == 4 and self.correct_index is not None

    @property
    def srs_state(self) -> SrsState:
        return SrsState(
            ease_factor=self.ease_factor,
            interval_days=self.interval_days,
            repetitions=self.repetitions,
            lapses=self.lapses,
            due_at=self.due_at,
        )

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> Card:
        raw_options = row["options_json"]
        options: tuple[str, ...] = ()
        if raw_options:
            decoded = json.loads(raw_options)
            if isinstance(decoded, list):
                options = tuple(str(option) for option in decoded)
        return cls(
            id=str(row["id"]),
            deck_id=str(row["deck_id"]),
            question=str(row["question"]),
            answer=str(row["answer"]),
            explanation=str(row["explanation"] or ""),
            options=options,
            correct_index=row["correct_index"],
            kind=str(row["kind"]),
            ease_factor=float(row["ease_factor"]),
            interval_days=int(row["interval_days"]),
            repetitions=int(row["repetitions"]),
            lapses=int(row["lapses"]),
            due_at=parse_iso(row["due_at"]),
            created_at=parse_iso(row["created_at"]),
            last_reviewed_at=(
                parse_iso(row["last_reviewed_at"]) if row["last_reviewed_at"] else None
            ),
        )


@dataclass(frozen=True, slots=True)
class Review:
    id: int
    card_id: str
    rating: int
    reviewed_at: datetime
    prev_interval: int
    next_interval: int
    prev_ease: float
    next_ease: float

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> Review:
        return cls(
            id=int(row["id"]),
            card_id=str(row["card_id"]),
            rating=int(row["rating"]),
            reviewed_at=parse_iso(row["reviewed_at"]),
            prev_interval=int(row["prev_interval"]),
            next_interval=int(row["next_interval"]),
            prev_ease=float(row["prev_ease"]),
            next_ease=float(row["next_ease"]),
        )


@dataclass(frozen=True, slots=True)
class QuizSession:
    id: str
    user_id: int
    deck_id: str
    mode: str
    started_at: datetime
    completed_at: datetime | None
    answered: int
    correct: int

    @property
    def is_open(self) -> bool:
        return self.completed_at is None

    @property
    def accuracy(self) -> float:
        if self.answered == 0:
            return 0.0
        return self.correct / self.answered

    @classmethod
    def from_row(cls, row: aiosqlite.Row) -> QuizSession:
        return cls(
            id=str(row["id"]),
            user_id=int(row["user_id"]),
            deck_id=str(row["deck_id"]),
            mode=str(row["mode"]),
            started_at=parse_iso(row["started_at"]),
            completed_at=(
                parse_iso(row["completed_at"]) if row["completed_at"] else None
            ),
            answered=int(row["answered"]),
            correct=int(row["correct"]),
        )


@dataclass(frozen=True, slots=True)
class SessionItem:
    session_id: str
    card_id: str
    position: int
    answered_at: datetime | None
    rating: int | None

    @classmethod
    def from_row(cls, row: aiosqlite.Row, *, prefix: str = "") -> SessionItem:
        def key(name: str) -> Any:
            return row[f"{prefix}{name}"] if prefix else row[name]

        answered_raw = key("answered_at")
        rating_raw = key("rating")
        return cls(
            session_id=str(key("session_id")),
            card_id=str(key("card_id")),
            position=int(key("position")),
            answered_at=parse_iso(answered_raw) if answered_raw else None,
            rating=int(rating_raw) if rating_raw is not None else None,
        )
