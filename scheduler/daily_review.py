"""Daily due-card reminders on an APScheduler cron trigger."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Protocol

from aiogram.types import InlineKeyboardMarkup
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from bot import keyboards as kb
from bot.services import Services
from bot.texts import reminder_text
from config import Settings
from db.models import Deck

logger = logging.getLogger(__name__)

JOB_ID = "daily_review"
MAX_DECKS_PER_REMINDER = 3


class ReminderSender(Protocol):
    async def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: InlineKeyboardMarkup | None = None,
    ) -> Any: ...


@dataclass(frozen=True, slots=True)
class ReminderReport:
    due_users: int
    sent: int
    skipped: int
    failed: int


class DailyReviewJob:
    """Notify each user at most once per UTC day when cards are due."""

    def __init__(
        self,
        services: Services,
        bot: ReminderSender,
        *,
        deck_limit: int = MAX_DECKS_PER_REMINDER,
    ) -> None:
        self._services = services
        self._bot = bot
        self._deck_limit = deck_limit

    async def run(self) -> ReminderReport:
        now = self._services.now()
        grouped = await self._services.cards.due_by_user(now)
        sent = 0
        skipped = 0
        failed = 0
        for user_id, rows in sorted(grouped.items()):
            if not rows:
                continue
            if not self._services.settings.is_user_allowed(user_id):
                logger.info("reminder_skipped_disallowed", extra={"user_id": user_id})
                skipped += 1
                continue
            try:
                claimed = await self._services.reminders.claim(user_id, now)
            except Exception:
                logger.exception("reminder_claim_failed", extra={"user_id": user_id})
                failed += 1
                continue
            if not claimed:
                skipped += 1
                continue
            try:
                await self._send(user_id, rows)
            except Exception:
                logger.exception("daily_reminder_failed", extra={"user_id": user_id})
                failed += 1
                try:
                    await self._services.reminders.release(user_id, now)
                except Exception:
                    logger.exception("reminder_release_failed", extra={"user_id": user_id})
            else:
                sent += 1
        report = ReminderReport(
            due_users=len(grouped), sent=sent, skipped=skipped, failed=failed
        )
        logger.info(
            "daily_review_finished",
            extra={
                "due_users": report.due_users,
                "sent": report.sent,
                "skipped": report.skipped,
                "failed": report.failed,
            },
        )
        return report

    async def _send(self, user_id: int, rows: list[tuple[Deck, int]]) -> None:
        await self._bot.send_message(
            chat_id=user_id,
            text=reminder_text(rows),
            reply_markup=kb.due_overview_keyboard(rows[: self._deck_limit]),
        )


def create_scheduler(settings: Settings, job: DailyReviewJob) -> AsyncIOScheduler:
    scheduler = AsyncIOScheduler(timezone=settings.tzinfo)
    scheduler.add_job(
        job.run,
        trigger=CronTrigger(
            hour=settings.review_hour,
            minute=settings.review_minute,
            timezone=settings.tzinfo,
        ),
        id=JOB_ID,
        replace_existing=True,
        coalesce=True,
        max_instances=1,
        misfire_grace_time=3600,
    )
    return scheduler
