"""Review commands and resumable quiz callbacks."""

from __future__ import annotations

from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot import keyboards as kb
from bot.quiz_session import (
    QuizError,
    QuizStep,
    current_step,
    deck_due_count,
    finish_session,
    load_session,
    record_mcq_answer,
    record_rating,
    start_quiz,
)
from bot.services import Services
from bot.states import QuizStates
from bot.texts import (
    DUE_OVERVIEW_LIMIT,
    answer_reveal_text,
    deck_empty_text,
    due_overview_text,
    mcq_feedback_text,
    mcq_toast,
    no_cards_due_text,
    no_mcq_text,
    question_text,
    rating_toast,
    summary_text,
)
from bot.ui import edit_message, safe_answer
from db.models import Deck, QuizSession


async def _resolve_deck(services: Services, user_id: int, query: str) -> Deck | None:
    decks = await services.decks.list_decks(user_id, limit=100)
    lowered = query.casefold()
    by_id = [deck for deck in decks if deck.id.startswith(lowered)]
    if len(by_id) == 1:
        return by_id[0]
    if by_id:
        return None
    exact = [deck for deck in decks if deck.title.casefold() == lowered]
    if len(exact) == 1:
        return exact[0]
    prefix = [deck for deck in decks if deck.title.casefold().startswith(lowered)]
    if len(prefix) == 1:
        return prefix[0]
    if prefix:
        return None
    contains = [deck for deck in decks if lowered in deck.title.casefold()]
    return contains[0] if len(contains) == 1 else None


async def _remember_question(state: FSMContext, step: QuizStep) -> None:
    await state.set_state(
        QuizStates.mcq_answering if step.card.is_mcq else QuizStates.previewing_answer
    )
    await state.update_data(
        quiz_session_id=step.session.id,
        quiz_card_id=step.card.id,
        quiz_answer_revealed=False,
        quiz_mcq_answered=False,
        quiz_mode=step.session.mode,
    )


async def _remember_answer(state: FSMContext, step: QuizStep) -> None:
    await state.set_state(QuizStates.awaiting_rating)
    await state.update_data(
        quiz_session_id=step.session.id,
        quiz_card_id=step.card.id,
        quiz_answer_revealed=True,
        quiz_mcq_answered=False,
        quiz_mode=step.session.mode,
    )


async def _summary_payload(
    services: Services, session: QuizSession, *, ended_early: bool
) -> tuple[str, object]:
    deck = await services.decks.get_deck(session.deck_id, session.user_id)
    title = deck.title if deck is not None else "Deck"
    due_now = await deck_due_count(services, session)
    text = summary_text(session, title, due_now, ended_early=ended_early)
    return text, kb.session_summary_keyboard(session.deck_id, session.mode)


async def _finish_view(
    callback: CallbackQuery,
    state: FSMContext,
    services: Services,
    session: QuizSession,
    *,
    ended_early: bool = False,
) -> None:
    await state.set_state(QuizStates.finished)
    await state.update_data(
        quiz_session_id=None,
        quiz_card_id=None,
        quiz_answer_revealed=False,
        quiz_mcq_answered=True,
    )
    text, markup = await _summary_payload(services, session, ended_early=ended_early)
    if isinstance(callback.message, Message):
        await edit_message(callback.message, text, reply_markup=markup)


async def _edit_question(
    callback: CallbackQuery, state: FSMContext, step: QuizStep
) -> None:
    await _remember_question(state, step)
    if isinstance(callback.message, Message):
        await edit_message(
            callback.message,
            question_text(step.card, step.position, step.total, step.deck_title),
            reply_markup=kb.question_keyboard(
                step.session.id, is_mcq=step.card.is_mcq
            ),
        )


async def _send_due_overview(message: Message, services: Services, user_id: int) -> None:
    rows = await services.decks.due_decks(
        user_id, services.now(), limit=DUE_OVERVIEW_LIMIT * 5
    )
    markup = kb.due_overview_keyboard(rows[:DUE_OVERVIEW_LIMIT]) if rows else None
    await message.answer(due_overview_text(rows), reply_markup=markup)


async def _start_deck(
    message: Message,
    user_id: int,
    state: FSMContext,
    services: Services,
    deck: Deck,
    *,
    mode: str,
) -> None:
    total = await services.decks.count_deck_cards(deck.id)
    if total == 0:
        await message.answer(deck_empty_text(deck))
        return
    step = await start_quiz(services, user_id, deck.id, mode=mode)
    if step is None:
        if mode == "mcq":
            await message.answer(no_mcq_text(deck))
        elif mode == "due":
            await message.answer(
                no_cards_due_text(deck), reply_markup=kb.no_due_keyboard(deck.id)
            )
        else:
            await message.answer(deck_empty_text(deck))
        return
    await _remember_question(state, step)
    await message.answer(
        question_text(step.card, step.position, step.total, step.deck_title),
        reply_markup=kb.question_keyboard(step.session.id, is_mcq=step.card.is_mcq),
    )


async def review_command(
    message: Message,
    command: CommandObject,
    state: FSMContext,
    services: Services,
) -> None:
    query = (command.args or "").strip()
    if not query:
        await _send_due_overview(message, services, message.from_user.id)
        return
    deck = await _resolve_deck(services, message.from_user.id, query)
    if deck is None:
        await message.answer(
            "No single deck matches that name. Use /decks to open a deck and start "
            "the review from there."
        )
        return
    await _start_deck(
        message, message.from_user.id, state, services, deck, mode="due"
    )


async def due_command(message: Message, services: Services) -> None:
    await _send_due_overview(message, services, message.from_user.id)


async def quiz_start(
    callback: CallbackQuery,
    callback_data: kb.QuizStartCB,
    state: FSMContext,
    services: Services,
) -> None:
    deck = await services.decks.get_deck(callback_data.deck_id, callback.from_user.id)
    if deck is None:
        await safe_answer(callback, "That deck is no longer available.", show_alert=True)
        return
    await safe_answer(callback, "Starting review")
    if not isinstance(callback.message, Message):
        return
    await _start_deck(
        callback.message,
        callback.from_user.id,
        state,
        services,
        deck,
        mode=callback_data.mode,
    )


async def quiz_show(
    callback: CallbackQuery,
    callback_data: kb.QuizShowCB,
    state: FSMContext,
    services: Services,
) -> None:
    try:
        session = await load_session(services, callback_data.session_id, callback.from_user.id)
    except QuizError as exc:
        await safe_answer(callback, str(exc), show_alert=True)
        return
    step = await current_step(services, session)
    if step is None:
        session = await finish_session(services, session.id, callback.from_user.id)
        await _finish_view(callback, state, services, session)
        await safe_answer(callback, "Session complete")
        return
    if step.card.is_mcq:
        await safe_answer(
            callback, "Use the A-D buttons for multiple-choice cards.", show_alert=True
        )
        return
    await _remember_answer(state, step)
    await safe_answer(callback, "Rate your recall")
    if isinstance(callback.message, Message):
        await edit_message(
            callback.message,
            answer_reveal_text(step.card),
            reply_markup=kb.rating_keyboard(step.session.id),
        )


async def quiz_rate(
    callback: CallbackQuery,
    callback_data: kb.QuizRateCB,
    state: FSMContext,
    services: Services,
) -> None:
    user_id = callback.from_user.id
    try:
        session = await load_session(services, callback_data.session_id, user_id)
    except QuizError as exc:
        await safe_answer(callback, str(exc), show_alert=True)
        return
    step = await current_step(services, session)
    if step is None:
        session = await finish_session(services, session.id, user_id)
        await _finish_view(callback, state, services, session)
        await safe_answer(callback, "Session complete")
        return
    if step.card.is_mcq:
        await safe_answer(
            callback, "Use the A-D buttons for multiple-choice cards.", show_alert=True
        )
        return
    data = await state.get_data()
    fresh = (
        data.get("quiz_session_id") == session.id
        and data.get("quiz_card_id") == step.card.id
        and bool(data.get("quiz_answer_revealed"))
    )
    if not fresh:
        await safe_answer(callback, "That card was already answered.")
        await _edit_question(callback, state, step)
        return
    try:
        result = await record_rating(services, session.id, user_id, callback_data.quality)
    except QuizError as exc:
        if exc.code == "finished":
            session = await finish_session(services, session.id, user_id)
            await _finish_view(callback, state, services, session)
            await safe_answer(callback, "Session complete")
        else:
            await safe_answer(callback, str(exc), show_alert=True)
        return
    await safe_answer(callback, rating_toast(result.rating, result.outcome.interval_days))
    if result.completed:
        await _finish_view(callback, state, services, result.session)
        return
    next_step = await current_step(services, result.session)
    if next_step is None:
        session = await finish_session(services, result.session.id, user_id)
        await _finish_view(callback, state, services, session)
        return
    await _edit_question(callback, state, next_step)


async def quiz_mcq(
    callback: CallbackQuery,
    callback_data: kb.QuizMcqCB,
    state: FSMContext,
    services: Services,
) -> None:
    user_id = callback.from_user.id
    try:
        session = await load_session(services, callback_data.session_id, user_id)
    except QuizError as exc:
        await safe_answer(callback, str(exc), show_alert=True)
        return
    step = await current_step(services, session)
    if step is None:
        session = await finish_session(services, session.id, user_id)
        await _finish_view(callback, state, services, session)
        await safe_answer(callback, "Session complete")
        return
    data = await state.get_data()
    fresh = (
        data.get("quiz_session_id") == session.id
        and data.get("quiz_card_id") == step.card.id
        and not bool(data.get("quiz_mcq_answered"))
    )
    if not fresh:
        await safe_answer(callback, "That card was already answered.")
        await _edit_question(callback, state, step)
        return
    try:
        result = await record_mcq_answer(
            services, session.id, user_id, callback_data.index
        )
    except QuizError as exc:
        if exc.code == "finished":
            session = await finish_session(services, session.id, user_id)
            await _finish_view(callback, state, services, session)
            await safe_answer(callback, "Session complete")
        else:
            await safe_answer(callback, str(exc), show_alert=True)
        return
    await state.set_state(QuizStates.mcq_answering)
    await state.update_data(
        quiz_session_id=session.id,
        quiz_card_id=result.card.id,
        quiz_answer_revealed=False,
        quiz_mcq_answered=True,
    )
    await safe_answer(callback, mcq_toast(result.correct))
    if isinstance(callback.message, Message):
        await edit_message(
            callback.message,
            mcq_feedback_text(result.card, result.chosen_index, result.correct),
            reply_markup=kb.mcq_feedback_keyboard(
                session.id, last_card=result.completed
            ),
        )


async def quiz_next(
    callback: CallbackQuery,
    callback_data: kb.QuizNextCB,
    state: FSMContext,
    services: Services,
) -> None:
    user_id = callback.from_user.id
    try:
        session = await load_session(
            services, callback_data.session_id, user_id, allow_completed=True
        )
    except QuizError as exc:
        await safe_answer(callback, str(exc), show_alert=True)
        return
    if session.completed_at is not None:
        await _finish_view(callback, state, services, session)
        await safe_answer(callback, "Session complete")
        return
    step = await current_step(services, session)
    if step is None:
        session = await finish_session(services, session.id, user_id)
        await _finish_view(callback, state, services, session)
        await safe_answer(callback, "Session complete")
        return
    await safe_answer(callback, None)
    await _edit_question(callback, state, step)


async def quiz_end(
    callback: CallbackQuery,
    callback_data: kb.QuizEndCB,
    state: FSMContext,
    services: Services,
) -> None:
    user_id = callback.from_user.id
    try:
        session = await load_session(
            services, callback_data.session_id, user_id, allow_completed=True
        )
    except QuizError as exc:
        await safe_answer(callback, str(exc), show_alert=True)
        return
    remaining = await services.quizzes.remaining(session.id)
    ended_early = session.completed_at is None and remaining > 0
    session = await finish_session(services, session.id, user_id)
    await safe_answer(callback, "Session ended" if ended_early else "Session complete")
    await _finish_view(callback, state, services, session, ended_early=ended_early)


def build_router() -> Router:
    router = Router()
    router.message.register(review_command, Command("review"))
    router.message.register(due_command, Command("due"))
    router.callback_query.register(quiz_start, kb.QuizStartCB.filter())
    router.callback_query.register(quiz_show, kb.QuizShowCB.filter())
    router.callback_query.register(quiz_rate, kb.QuizRateCB.filter())
    router.callback_query.register(quiz_mcq, kb.QuizMcqCB.filter())
    router.callback_query.register(quiz_next, kb.QuizNextCB.filter())
    router.callback_query.register(quiz_end, kb.QuizEndCB.filter())
    return router
