"""A faithful SuperMemo-2 scheduler.

The algorithm follows the canonical SM-2 pseudocode:

* the interval for a successful repetition is computed with the ease factor
  that the card had before the current review,
* the ease factor is then updated with
  EF + (0.1 - (5-q) * (0.08 + (5-q) * 0.02)) and clamped to a minimum of 1.3,
* a quality below 3 resets the repetition counter and interval but still counts
  a lapse and still applies the ease-factor formula, as the product spec requires.

All functions are pure: callers pass an explicit timestamp and receive a new,
frozen state object.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

MIN_EASE_FACTOR = 1.3
DEFAULT_EASE_FACTOR = 2.5
FIRST_INTERVAL_DAYS = 1
SECOND_INTERVAL_DAYS = 6
PASSING_QUALITY = 3

RATING_AGAIN = 2
RATING_HARD = 3
RATING_GOOD = 4
RATING_EASY = 5

RATINGS: tuple[int, ...] = (RATING_AGAIN, RATING_HARD, RATING_GOOD, RATING_EASY)
RATING_LABELS: dict[int, str] = {
    RATING_AGAIN: "Again",
    RATING_HARD: "Hard",
    RATING_GOOD: "Good",
    RATING_EASY: "Easy",
}


@dataclass(frozen=True, slots=True)
class SrsState:
    """Scheduling state for one card."""

    ease_factor: float = DEFAULT_EASE_FACTOR
    interval_days: int = 0
    repetitions: int = 0
    lapses: int = 0
    due_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class SrsOutcome:
    """Result of grading one card."""

    previous: SrsState
    state: SrsState
    quality: int
    is_lapse: bool

    @property
    def due_at(self) -> datetime:
        if self.state.due_at is None:
            raise ValueError("scheduled outcome has no due date")
        return self.state.due_at

    @property
    def interval_days(self) -> int:
        return self.state.interval_days

    @property
    def ease_factor(self) -> float:
        return self.state.ease_factor

    @property
    def repetitions(self) -> int:
        return self.state.repetitions

    @property
    def lapses(self) -> int:
        return self.state.lapses


def ensure_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC)


def ease_factor_after(current: float, quality: int) -> float:
    """Apply the SM-2 ease update, clamped so a card never becomes impossible."""

    if not 0 <= quality <= 5:
        raise ValueError(f"quality must be between 0 and 5, got {quality}")
    delta = 0.1 - (5 - quality) * (0.08 + (5 - quality) * 0.02)
    return max(MIN_EASE_FACTOR, round(current + delta, 4))


def schedule(state: SrsState, quality: int, now: datetime) -> SrsOutcome:
    """Grade a card and return the next scheduling state."""

    if not 0 <= quality <= 5:
        raise ValueError(f"quality must be between 0 and 5, got {quality}")
    moment = ensure_utc(now)

    if quality < PASSING_QUALITY:
        interval_days = FIRST_INTERVAL_DAYS
        repetitions = 0
        lapses = state.lapses + 1
        is_lapse = True
    else:
        repetitions = state.repetitions + 1
        if repetitions == 1:
            interval_days = FIRST_INTERVAL_DAYS
        elif repetitions == 2:
            interval_days = SECOND_INTERVAL_DAYS
        else:
            interval_days = max(1, round(state.interval_days * state.ease_factor))
        lapses = state.lapses
        is_lapse = False

    new_state = SrsState(
        ease_factor=ease_factor_after(state.ease_factor, quality),
        interval_days=interval_days,
        repetitions=repetitions,
        lapses=lapses,
        due_at=moment + timedelta(days=interval_days),
    )
    return SrsOutcome(previous=state, state=new_state, quality=quality, is_lapse=is_lapse)


def is_due(state: SrsState, now: datetime) -> bool:
    """A card without a due date is immediately reviewable."""

    if state.due_at is None:
        return True
    return state.due_at <= ensure_utc(now)


def retention_rate(reviews: Iterable[int | object]) -> float:
    """Share of reviews rated 3 or higher.

    Accepts plain quality scores or objects exposing a rating attribute.
    An empty history has no retention, which is reported as 0.0.
    """

    ratings: list[int] = []
    for item in reviews:
        if isinstance(item, int):
            ratings.append(item)
        else:
            rating = getattr(item, "rating", None)
            if rating is None:
                raise TypeError("retention_rate expects ratings or objects with a rating")
            ratings.append(int(rating))
    if not ratings:
        return 0.0
    successful = sum(1 for rating in ratings if rating >= PASSING_QUALITY)
    return successful / len(ratings)


def rating_label(quality: int) -> str:
    try:
        return RATING_LABELS[quality]
    except KeyError:
        raise ValueError(f"unknown rating {quality}") from None
