"""Resumable quiz sessions backed entirely by SQLite.

The FSM only remembers which card is on screen; every answer is written to the
database immediately. Callbacks therefore keep working after a restart, and any
duplicate or late callback is detected by comparing the persisted next item with
the card recorded in the FSM.
"""

from __future__ import annotations

from dataclasses import dataclass

from bot.services import Services
from db.card_store import ReviewConflictError
from db.models import Card, QuizSession
from srs.sm2_engine import RATING_AGAIN, RATING_GOOD, RATINGS, SrsOutcome, schedule


class QuizError(RuntimeError):
    """A quiz action that cannot be completed, with a user-facing reason."""

    def __init__(self, message: str, *, code: str = "quiz_error") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True, slots=True)
class QuizStep:
    session: QuizSession
    card: Card
    position: int
    total: int
    deck_title: str


@dataclass(frozen=True, slots=True)
class RatingResult:
    session: QuizSession
    card: Card
    outcome: SrsOutcome
    rating: int
    remaining: int
    completed: bool


@dataclass(frozen=True, slots=True)
class McqResult:
    session: QuizSession
    card: Card
    chosen_index: int
    correct: bool
    outcome: SrsOutcome
    remaining: int
    completed: bool


async def load_session(
    services: Services,
    session_id: str,
    user_id: int,
    *,
    allow_completed: bool = False,
) -> QuizSession:
    session = await services.quizzes.get_session(session_id)
    if session is None:
        raise QuizError(
            "This quiz session is no longer available. Start a new review from /decks.",
            code="missing",
        )
    if session.user_id != user_id:
        raise QuizError("This review belongs to another account.", code="foreign")
    if session.completed_at is not None and not allow_completed:
        raise QuizError("This session is already finished.", code="completed")
    return session


async def current_step(services: Services, session: QuizSession) -> QuizStep | None:
    item = await services.quizzes.next_item(session.id)
    if item is None:
        return None
    item_row, card = item
    total = len(await services.quizzes.items_with_cards(session.id))
    deck = await services.decks.get_deck(session.deck_id, session.user_id)
    return QuizStep(
        session=session,
        card=card,
        position=item_row.position,
        total=total,
        deck_title=deck.title if deck is not None else "Deck",
    )


async def start_quiz(
    services: Services,
    user_id: int,
    deck_id: str,
    *,
    mode: str = "due",
) -> QuizStep | None:
    """Resume a matching open session, or choose cards for the requested mode."""

    deck = await services.decks.get_deck(deck_id, user_id)
    if deck is None:
        raise QuizError("That deck is no longer available.", code="missing_deck")

    async with services.operation_lock(f"quiz:{user_id}:{deck_id}"):
        session = await services.quizzes.open_session(user_id, deck_id)
        if session is not None and session.mode == mode:
            step = await current_step(services, session)
            if step is not None:
                return step
            await services.quizzes.complete_session(session.id, services.now())
            session = None

        cards = await _select_cards(services, user_id, deck_id, mode)
        if not cards:
            return None
        if session is not None:
            await services.quizzes.complete_session(session.id, services.now())
        session = await services.quizzes.create_session(
            user_id, deck_id, mode, [card.id for card in cards], services.now()
        )
        step = await current_step(services, session)
        if step is None:
            raise QuizError("The session was created without any cards.", code="empty")
        return step


async def _select_cards(
    services: Services, user_id: int, deck_id: str, mode: str
) -> list[Card]:
    now = services.now()
    if mode == "due":
        return await services.cards.due_cards(user_id, now, deck_id=deck_id)
    if mode == "free":
        return await services.cards.practice_cards(user_id, deck_id)
    if mode == "mcq":
        return await services.cards.mcq_cards(user_id, deck_id)
    raise QuizError(f"Unknown review mode: {mode}", code="bad_mode")


async def resume_step(
    services: Services, session_id: str, user_id: int
) -> QuizStep | None:
    session = await load_session(services, session_id, user_id, allow_completed=True)
    return await current_step(services, session)


async def record_rating(
    services: Services,
    session_id: str,
    user_id: int,
    quality: int,
) -> RatingResult:
    if quality not in RATINGS:
        raise QuizError("That rating is not recognised.", code="bad_rating")
    session = await load_session(services, session_id, user_id)
    item = await services.quizzes.next_item(session.id)
    if item is None:
        await services.quizzes.complete_session(session.id, services.now())
        raise QuizError("Every card in this session is already answered.", code="finished")
    _item_row, card = item

    now = services.now()
    outcome = schedule(card.srs_state, quality, now)
    try:
        await services.cards.record_review(
            card,
            outcome,
            quality,
            now,
            session_id=session.id,
            correct=quality >= 3,
        )
    except ReviewConflictError:
        raise QuizError("That card was already answered.", code="stale") from None
    refreshed = await services.quizzes.get_session(session.id)
    session = refreshed if refreshed is not None else session
    remaining = await services.quizzes.remaining(session.id)
    completed = remaining == 0
    if completed:
        session = await services.quizzes.complete_session(session.id, now)
    return RatingResult(
        session=session,
        card=card,
        outcome=outcome,
        rating=quality,
        remaining=remaining,
        completed=completed,
    )


async def record_mcq_answer(
    services: Services,
    session_id: str,
    user_id: int,
    chosen_index: int,
) -> McqResult:
    if not 0 <= chosen_index <= 3:
        raise QuizError("Choose one of the four options.", code="bad_choice")
    session = await load_session(services, session_id, user_id)
    item = await services.quizzes.next_item(session.id)
    if item is None:
        await services.quizzes.complete_session(session.id, services.now())
        raise QuizError("Every card in this session is already answered.", code="finished")
    _item_row, card = item
    if not card.is_mcq:
        raise QuizError("This card is not multiple choice.", code="not_mcq")

    correct = chosen_index == card.correct_index
    quality = RATING_GOOD if correct else RATING_AGAIN
    now = services.now()
    outcome = schedule(card.srs_state, quality, now)
    try:
        await services.cards.record_review(
            card,
            outcome,
            quality,
            now,
            session_id=session.id,
            correct=correct,
        )
    except ReviewConflictError:
        raise QuizError("That card was already answered.", code="stale") from None
    refreshed = await services.quizzes.get_session(session.id)
    session = refreshed if refreshed is not None else session
    remaining = await services.quizzes.remaining(session.id)
    completed = remaining == 0
    if completed:
        session = await services.quizzes.complete_session(session.id, now)
    return McqResult(
        session=session,
        card=card,
        chosen_index=chosen_index,
        correct=correct,
        outcome=outcome,
        remaining=remaining,
        completed=completed,
    )


async def finish_session(
    services: Services, session_id: str, user_id: int
) -> QuizSession:
    session = await load_session(services, session_id, user_id, allow_completed=True)
    if session.completed_at is None:
        session = await services.quizzes.complete_session(session.id, services.now())
    return session


async def deck_due_count(services: Services, session: QuizSession) -> int:
    counts = await services.decks.due_counts(session.user_id, services.now())
    return counts.get(session.deck_id, 0)
