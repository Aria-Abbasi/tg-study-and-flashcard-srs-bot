"""Matplotlib PNG charts for retention and deck mastery."""

from __future__ import annotations

import base64
import logging
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from io import BytesIO

from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure

logger = logging.getLogger(__name__)

RETENTION_DAYS = 30
MASTERED_THRESHOLD_DAYS = 21
_EMPTY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
)


@dataclass(frozen=True, slots=True)
class DailyAccuracy:
    day: date
    total: int
    correct: int

    @property
    def accuracy(self) -> float | None:
        if self.total == 0:
            return None
        return self.correct / self.total


@dataclass(frozen=True, slots=True)
class DeckMastery:
    deck_id: str
    title: str
    mastered: int
    total: int

    @property
    def ratio(self) -> float:
        if self.total == 0:
            return 0.0
        return self.mastered / self.total


def build_daily_accuracy(
    points: Iterable[tuple[datetime, int]],
    *,
    end: date,
    days: int = RETENTION_DAYS,
) -> list[DailyAccuracy]:
    """Bucket ratings into one entry per day of the trailing window."""

    if days < 1:
        raise ValueError("days must be positive")
    window = [end - timedelta(days=offset) for offset in range(days - 1, -1, -1)]
    buckets: dict[date, list[int]] = {day: [0, 0] for day in window}
    for reviewed_at, rating in points:
        moment = reviewed_at if reviewed_at.tzinfo else reviewed_at.replace(tzinfo=UTC)
        day = moment.astimezone(UTC).date()
        bucket = buckets.get(day)
        if bucket is None:
            continue
        bucket[0] += 1
        if rating >= 3:
            bucket[1] += 1
    return [
        DailyAccuracy(day=day, total=buckets[day][0], correct=buckets[day][1])
        for day in window
    ]


class ChartRenderer:
    """Render study analytics without touching global pyplot state."""

    def __init__(self, *, dpi: int = 110, figure_size: tuple[float, float] = (9.4, 4.4)) -> None:
        self._dpi = dpi
        self._figure_size = figure_size

    def render(
        self,
        daily: Sequence[DailyAccuracy],
        mastery: Sequence[DeckMastery],
        *,
        title: str = "Study overview",
    ) -> BytesIO:
        buffer = BytesIO()
        try:
            figure = self._build_figure(daily, mastery, title)
            FigureCanvasAgg(figure).print_png(buffer)
        except Exception:
            logger.exception("chart_render_failed")
            buffer = self._error_buffer(title)
        buffer.seek(0)
        return buffer

    def _build_figure(
        self,
        daily: Sequence[DailyAccuracy],
        mastery: Sequence[DeckMastery],
        title: str,
    ) -> Figure:
        figure = Figure(figsize=self._figure_size, dpi=self._dpi, facecolor="white")
        retention_ax, mastery_ax = figure.subplots(1, 2)
        self._draw_retention(retention_ax, daily)
        self._draw_mastery(mastery_ax, mastery)
        figure.suptitle(title, fontsize=12)
        figure.tight_layout(rect=(0.0, 0.0, 1.0, 0.94))
        return figure

    @staticmethod
    def _draw_retention(axis, daily: Sequence[DailyAccuracy]) -> None:
        axis.set_title(f"{RETENTION_DAYS}-day retention", fontsize=10)
        points = list(daily)
        if not any(point.total for point in points):
            axis.text(
                0.5,
                0.5,
                "No reviews yet\nStudy a few cards to see retention",
                ha="center",
                va="center",
                transform=axis.transAxes,
                fontsize=9,
                color="#666666",
            )
            axis.set_axis_off()
            return
        values = [
            point.accuracy * 100 if point.accuracy is not None else None for point in points
        ]
        positions = list(range(len(points)))
        plot_values = [value if value is not None else float("nan") for value in values]
        axis.plot(positions, plot_values, color="#2f6f4f", marker="o", markersize=3, linewidth=1.4)
        axis.set_ylim(0, 105)
        axis.set_xlim(0, max(1, len(points) - 1))
        axis.set_ylabel("Accuracy (%)", fontsize=9)
        axis.set_xlabel("Last 30 days", fontsize=9)
        axis.grid(True, alpha=0.25, linewidth=0.6)
        ticks = positions[::5]
        if positions and positions[-1] not in ticks:
            ticks.append(positions[-1])
        axis.set_xticks(ticks)
        axis.set_xticklabels([points[index].day.strftime("%d %b") for index in ticks], fontsize=7)
        axis.tick_params(axis="y", labelsize=8)

    @staticmethod
    def _draw_mastery(axis, mastery: Sequence[DeckMastery]) -> None:
        axis.set_title("Deck mastery", fontsize=10)
        rows = list(mastery)[:8]
        if not rows:
            axis.text(
                0.5,
                0.5,
                "No decks yet\nUpload notes to build your first deck",
                ha="center",
                va="center",
                transform=axis.transAxes,
                fontsize=9,
                color="#666666",
            )
            axis.set_axis_off()
            return
        labels = [
            row.title if len(row.title) <= 24 else f"{row.title[:21]}..."
            for row in reversed(rows)
        ]
        ratios = [row.ratio * 100 for row in reversed(rows)]
        positions = list(range(len(rows)))
        axis.barh(positions, ratios, color="#4361a8", height=0.6)
        axis.set_yticks(positions)
        axis.set_yticklabels(labels, fontsize=8)
        axis.set_xlim(0, 100)
        axis.set_xlabel(f"Cards with interval >= {MASTERED_THRESHOLD_DAYS} days (%)", fontsize=8)
        axis.grid(True, axis="x", alpha=0.25, linewidth=0.6)
        axis.tick_params(axis="x", labelsize=8)
        for position, row in zip(positions, reversed(rows), strict=True):
            axis.text(
                min(99.0, row.ratio * 100 + 2),
                position,
                f"{row.mastered}/{row.total}",
                va="center",
                fontsize=7,
                color="#333333",
            )

    def _error_buffer(self, title: str) -> BytesIO:
        buffer = BytesIO()
        try:
            figure = Figure(figsize=(6.0, 3.0), dpi=100, facecolor="white")
            axis = figure.subplots(1, 1)
            axis.set_axis_off()
            axis.text(
                0.5,
                0.5,
                "Charts are unavailable right now.\nYour review data is safe.",
                ha="center",
                va="center",
                transform=axis.transAxes,
                fontsize=10,
            )
            axis.set_title(title, fontsize=11)
            FigureCanvasAgg(figure).print_png(buffer)
        except Exception:
            logger.exception("chart_error_render_failed")
            return BytesIO(_EMPTY_PNG)
        buffer.seek(0)
        return buffer
