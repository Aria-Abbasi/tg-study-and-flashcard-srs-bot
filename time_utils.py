"""UTC timestamp helpers shared by stores, handlers, and tests."""

from __future__ import annotations

from datetime import UTC, datetime, time


def utc_now() -> datetime:
    return datetime.now(tz=UTC)


def to_iso(value: datetime) -> str:
    """Serialise an aware datetime as an ISO-8601 UTC string."""

    if value.tzinfo is None:
        raise ValueError("timestamps must be timezone-aware")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def parse_iso(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def day_key(value: datetime) -> str:
    return value.astimezone(UTC).date().isoformat()


def day_start(value: datetime) -> datetime:
    current = value.astimezone(UTC)
    return datetime.combine(current.date(), time.min, tzinfo=UTC)


def humanise_interval(days: int) -> str:
    """Short human readable label for a review interval."""

    if days <= 0:
        return "today"
    if days == 1:
        return "tomorrow"
    if days < 30:
        return f"in {days} days"
    if days < 365:
        months = max(1, round(days / 30))
        return f"in {months} month{'s' if months != 1 else ''}"
    years = max(1, round(days / 365))
    return f"in {years} year{'s' if years != 1 else ''}"
