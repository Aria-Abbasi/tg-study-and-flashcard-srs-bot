"""Start, help and cancel commands."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import Message

from bot.services import Services
from bot.texts import CANCELLED_TEXT, HELP_TEXT, NOTHING_TO_CANCEL_TEXT, WELCOME_TEXT


async def start_command(message: Message, services: Services) -> None:
    await message.answer(WELCOME_TEXT)


async def help_command(message: Message, services: Services) -> None:
    await message.answer(HELP_TEXT)


async def cancel_command(message: Message, state: FSMContext) -> None:
    current_state = await state.get_state()
    if current_state is None:
        await message.answer(NOTHING_TO_CANCEL_TEXT)
        return
    await state.clear()
    await message.answer(CANCELLED_TEXT)


def build_router() -> Router:
    router = Router()
    router.message.register(start_command, Command("start"))
    router.message.register(help_command, Command("help"))
    router.message.register(cancel_command, Command("cancel"))
    return router
