"""SM-2 formula, rating map and retention edge cases."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from srs.sm2_engine import (
    RATING_AGAIN,
    RATING_EASY,
    RATING_GOOD,
    RATING_HARD,
    RATINGS,
    SrsState,
    is_due,
    rating_label,
    retention_rate,
    schedule,
)

NOW = datetime(2025, 3, 10, 9, 0, tzinfo=UTC)


def test_first_and_second_success_intervals() -> None:
    first = schedule(SrsState(), RATING_GOOD, NOW)
    assert first.interval_days == 1
    assert first.repetitions == 1
    assert first.due_at == NOW + timedelta(days=1)
    assert first.ease_factor == pytest.approx(2.5)

    second = schedule(first.state, RATING_GOOD, first.due_at)
    assert second.interval_days == 6
    assert second.repetitions == 2
    assert second.due_at == NOW + timedelta(days=7)


def test_third_success_multiplies_interval_by_ease() -> None:
    state = SrsState(ease_factor=2.5, interval_days=6, repetitions=2)
    good = schedule(state, RATING_GOOD, NOW)
    assert good.interval_days == 15
    assert good.due_at == NOW + timedelta(days=15)
    assert good.repetitions == 3

    hard = schedule(state, RATING_HARD, NOW)
    assert hard.interval_days == 15
    assert hard.ease_factor == pytest.approx(2.36)


def test_again_resets_interval_and_counts_lapse() -> None:
    state = SrsState(ease_factor=2.5, interval_days=30, repetitions=4, lapses=1)
    outcome = schedule(state, RATING_AGAIN, NOW)
    assert outcome.is_lapse is True
    assert outcome.repetitions == 0
    assert outcome.interval_days == 1
    assert outcome.due_at == NOW + timedelta(days=1)
    assert outcome.lapses == 2
    assert outcome.ease_factor == pytest.approx(2.18)


def test_ease_factor_increases_decreases_and_clamps() -> None:
    easy = schedule(SrsState(), RATING_EASY, NOW)
    assert easy.ease_factor == pytest.approx(2.6)

    hard = schedule(SrsState(), RATING_HARD, NOW)
    assert hard.ease_factor == pytest.approx(2.36)

    clamped = schedule(SrsState(ease_factor=1.3), RATING_AGAIN, NOW)
    assert clamped.ease_factor == pytest.approx(1.3)

    with pytest.raises(ValueError):
        schedule(SrsState(), 6, NOW)
    with pytest.raises(ValueError):
        schedule(SrsState(), -1, NOW)


def test_rating_map_retention_and_due_boundaries() -> None:
    assert RATINGS == (2, 3, 4, 5)
    assert rating_label(2) == "Again"
    assert rating_label(5) == "Easy"
    assert retention_rate([]) == 0.0
    assert retention_rate([2, 3, 4, 5]) == 0.75
    assert retention_rate([3]) == 1.0
    assert retention_rate([2]) == 0.0

    assert is_due(SrsState(), NOW) is True
    assert is_due(SrsState(due_at=NOW), NOW) is True
    assert is_due(SrsState(due_at=NOW + timedelta(seconds=1)), NOW) is False
    assert is_due(SrsState(due_at=NOW - timedelta(days=1)), NOW) is True
