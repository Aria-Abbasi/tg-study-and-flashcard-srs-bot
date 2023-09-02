"""Entrypoint: polling, scheduler lifecycle and a network-free --check mode."""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
from collections.abc import Sequence

from analytics.charts import ChartRenderer
from bot.factory import create_bot, create_dispatcher, set_bot_commands
from bot.services import Services
from config import Settings, SettingsError
from db.card_store import CardStore
from db.database import Database
from db.deck_store import DeckStore
from db.quiz_store import QuizStore
from db.reminder_store import ReminderStore
from logging_setup import configure_logging
from nlp.card_generator import CardGenerator
from scheduler.daily_review import DailyReviewJob, create_scheduler
from services.llm import AsyncLLMClient
from time_utils import utc_now

logger = logging.getLogger(__name__)


def check_configuration() -> int:
    try:
        settings = Settings.from_env()
        settings.require_bot_token()
    except SettingsError as exc:
        sys.stderr.write(f"configuration error: {exc}\n")
        return 2
    parent = settings.database_path.parent
    if parent.exists() and not os.access(parent, os.W_OK):
        sys.stderr.write(f"database directory is not writable: {parent}\n")
        return 2
    summary = {
        "status": "ok",
        "database_path": str(settings.database_path),
        "allowed_users": len(settings.allowed_user_ids),
        "timezone": settings.timezone,
        "review_time": f"{settings.review_hour:02d}:{settings.review_minute:02d}",
        "model": settings.openai_model if settings.llm_enabled else "extractive-fallback",
        "max_cards_per_document": settings.max_cards_per_document,
        "log_level": settings.log_level,
    }
    sys.stdout.write(json.dumps(summary, indent=2) + "\n")
    return 0


async def run_bot() -> None:
    settings = Settings.from_env()
    settings.require_bot_token()
    configure_logging(settings.log_level, json_output=settings.log_json)
    logger.info(
        "starting",
        extra={
            "environment": settings.environment,
            "database_path": str(settings.database_path),
            "llm_enabled": settings.llm_enabled,
        },
    )

    database = Database(settings.database_path)
    await database.initialize()

    llm: AsyncLLMClient | None = None
    if settings.llm_enabled:
        llm = AsyncLLMClient(
            settings.openai_base_url,
            settings.openai_api_key,
            settings.openai_model,
            timeout=settings.llm_timeout_seconds,
            max_retries=settings.llm_max_retries,
        )

    services = Services(
        settings=settings,
        decks=DeckStore(database),
        cards=CardStore(database),
        quizzes=QuizStore(database),
        reminders=ReminderStore(database),
        generator=CardGenerator(llm, max_cards=settings.max_cards_per_document),
        charts=ChartRenderer(),
        clock=utc_now,
    )
    bot = create_bot(settings)
    dispatcher = create_dispatcher(services)
    await set_bot_commands(bot)

    scheduler = create_scheduler(settings, DailyReviewJob(services, bot))
    scheduler.start()

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for handled_signal in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(handled_signal, stop_event.set)
        except Exception:
            # Some event loops and platforms cannot install signal handlers.
            logger.debug("signal_handler_unavailable", extra={"signal": handled_signal.name})

    polling = asyncio.create_task(dispatcher.start_polling(bot, handle_signals=False))
    stopper = asyncio.create_task(stop_event.wait())
    try:
        done, _pending = await asyncio.wait(
            {polling, stopper}, return_when=asyncio.FIRST_COMPLETED
        )
        if polling in done:
            failure = polling.exception()
            if failure is not None:
                logger.error(
                    "polling_failed",
                    exc_info=(type(failure), failure, failure.__traceback__),
                )
    finally:
        logger.info("shutdown_started")
        stopper.cancel()
        await asyncio.gather(stopper, return_exceptions=True)
        await dispatcher.stop_polling()
        if not polling.done():
            try:
                await polling
            except asyncio.CancelledError:
                logger.info("polling_cancelled")
        scheduler.shutdown(wait=False)
        if llm is not None:
            await llm.close()
        await bot.session.close()
        await database.close()
        logger.info("shutdown_complete")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SM-2 study and flashcard Telegram bot")
    parser.add_argument(
        "--check",
        action="store_true",
        help="validate configuration and exit without contacting Telegram",
    )
    args = parser.parse_args(argv)
    if args.check:
        return check_configuration()
    try:
        asyncio.run(run_bot())
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
