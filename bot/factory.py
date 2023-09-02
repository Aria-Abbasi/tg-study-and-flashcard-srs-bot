"""Bot and dispatcher composition, commands and the global error handler."""

from __future__ import annotations

import logging

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand, ErrorEvent

from bot.handlers import common, decks, fallback, quiz, stats
from bot.middlewares import AccessMiddleware
from bot.services import Services
from bot.texts import ERROR_TEXT

logger = logging.getLogger(__name__)

BOT_COMMANDS: tuple[BotCommand, ...] = (
    BotCommand(command="start", description="Welcome and quick actions"),
    BotCommand(command="new", description="Create a deck from a document"),
    BotCommand(command="decks", description="Browse decks and due counts"),
    BotCommand(command="review", description="Start a due review"),
    BotCommand(command="due", description="Show decks that are due"),
    BotCommand(command="stats", description="Retention chart and mastery"),
    BotCommand(command="delete", description="Delete a deck"),
    BotCommand(command="help", description="Command reference"),
    BotCommand(command="cancel", description="Cancel the current step"),
)


def create_bot(settings) -> Bot:
    return Bot(
        token=settings.require_bot_token(),
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )


async def set_bot_commands(bot: Bot) -> None:
    await bot.set_my_commands(list(BOT_COMMANDS))


async def handle_error(event: ErrorEvent) -> bool:
    exception = event.exception
    logger.error(
        "update_failed",
        exc_info=(type(exception), exception, exception.__traceback__),
        extra={"status": "error"},
    )
    update = event.update
    try:
        if update.callback_query is not None:
            await update.callback_query.answer(ERROR_TEXT, show_alert=True)
        elif update.message is not None:
            await update.message.answer(ERROR_TEXT)
    except TelegramAPIError:
        logger.warning("error_notification_failed", extra={"status": "error"})
    return True


def create_dispatcher(services: Services) -> Dispatcher:
    dispatcher = Dispatcher()
    access = AccessMiddleware(services)
    dispatcher.message.outer_middleware(access)
    dispatcher.callback_query.outer_middleware(access)
    dispatcher.include_router(common.build_router())
    dispatcher.include_router(decks.build_router())
    dispatcher.include_router(quiz.build_router())
    dispatcher.include_router(stats.build_router())
    dispatcher.include_router(fallback.build_router())
    dispatcher.errors.register(handle_error)
    logger.info("dispatcher_ready", extra={"status": "ok"})
    return dispatcher

