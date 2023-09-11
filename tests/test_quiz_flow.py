"""Quiz FSM: ratings, MCQ paths, stale callbacks and resumption."""

from __future__ import annotations

import asyncio
from datetime import timedelta

from aiogram.methods import EditMessageText, SendMessage

from bot import keyboards as kb
from bot.factory import create_dispatcher
from bot.quiz_session import QuizError, record_rating, start_quiz
from tests.conftest import (
    NOW,
    OTHER_USER,
    USER_ID,
    callback_update,
    feed,
    message_update,
)
from tests.support import button_data, mcq_seed, qa_seed


async def open_session_id(services, deck_id: str) -> str:
    session_row = await services.quizzes.open_session(USER_ID, deck_id)
    assert session_row is not None
    return session_row.id


async def test_each_rating_persists_and_finishes_session(
    dispatcher, bot, session, services, deck_factory, database
) -> None:
    cards = [qa_seed(f"Question number {index} about cell biology?") for index in range(4)]
    deck = await deck_factory(title="Ratings", cards=cards)
    await feed(dispatcher, bot, message_update("/review Ratings", update_id=30))
    assert "Card 1 of 4" in session.sent_texts()[-1]

    sid = await open_session_id(services, deck.id)
    for index, quality in enumerate((2, 3, 4, 5), start=1):
        await feed(
            dispatcher,
            bot,
            callback_update(
                kb.QuizShowCB(session_id=sid).pack(), update_id=100 + index
            ),
        )
        assert "Answer" in session.edited_texts()[-1]
        await feed(
            dispatcher,
            bot,
            callback_update(
                kb.QuizRateCB(session_id=sid, quality=quality).pack(),
                update_id=200 + index,
            ),
        )
        reviews = await database.fetch_one("SELECT COUNT(*) AS total FROM reviews")
        assert int(reviews["total"]) == index
        if index < 4:
            assert f"Card {index + 1} of 4" in session.edited_texts()[-1]

    final = session.edited_texts()[-1]
    assert "Session complete" in final
    assert "accuracy: 75%" in final
    stored = await services.quizzes.get_session(sid)
    assert stored.completed_at is not None
    assert stored.answered == 4
    assert stored.correct == 3
    cards_in_deck = await services.decks.deck_cards(deck.id, limit=10)
    assert [card.interval_days for card in cards_in_deck] == [1, 1, 1, 1]
    assert [round(card.ease_factor, 2) for card in cards_in_deck] == [2.18, 2.36, 2.5, 2.6]
    assert len(session.callbacks_answered()) == 8


async def test_mcq_paths_and_duplicate_answer(
    dispatcher, bot, session, services, deck_factory, database
) -> None:
    cards = [
        mcq_seed(
            question="Which organelle produces most ATP?",
            options=("Nucleus", "Mitochondrion", "Ribosome", "Golgi"),
            correct_index=1,
            answer="Mitochondrion",
        ),
        mcq_seed(
            question="Which base pairs with adenine in DNA?",
            options=("Guanine", "Thymine", "Cytosine", "Uracil"),
            correct_index=1,
            answer="Thymine",
        ),
    ]
    deck = await deck_factory(title="MCQ deck", cards=cards)
    await feed(
        dispatcher,
        bot,
        callback_update(kb.DeckOpenCB(deck_id=deck.id).pack(), update_id=39),
    )
    drill_data = button_data(
        session.of_type(EditMessageText)[-1].reply_markup, "MCQ drill"
    )
    await feed(dispatcher, bot, callback_update(drill_data, update_id=40))
    first_question = session.sent_texts()[-1]
    assert "multiple choice" in first_question
    assert "A. Nucleus" in first_question
    sid = await open_session_id(services, deck.id)
    opened = await services.quizzes.get_session(sid)
    assert opened is not None and opened.mode == "mcq"

    await feed(
        dispatcher,
        bot,
        callback_update(kb.QuizShowCB(session_id=sid).pack(), update_id=46),
    )
    assert "A-D" in (session.callbacks_answered()[-1].text or "")
    await feed(
        dispatcher,
        bot,
        callback_update(
            kb.QuizRateCB(session_id=sid, quality=5).pack(), update_id=47
        ),
    )
    assert "A-D" in (session.callbacks_answered()[-1].text or "")
    forged_reviews = await database.fetch_one("SELECT COUNT(*) AS total FROM reviews")
    assert int(forged_reviews["total"]) == 0

    await feed(
        dispatcher,
        bot,
        callback_update(kb.QuizMcqCB(session_id=sid, index=0).pack(), update_id=41),
    )
    feedback = session.edited_texts()[-1]
    assert "Not quite" in feedback
    assert "B. Mitochondrion" in feedback
    assert "check the explanation" in (session.callbacks_answered()[-1].text or "")
    first_reviews = await database.fetch_one("SELECT COUNT(*) AS total FROM reviews")
    assert int(first_reviews["total"]) == 1

    await feed(
        dispatcher,
        bot,
        callback_update(kb.QuizMcqCB(session_id=sid, index=0).pack(), update_id=42),
    )
    assert "already answered" in (session.callbacks_answered()[-1].text or "").lower()
    reviews = await database.fetch_one("SELECT COUNT(*) AS total FROM reviews")
    assert int(reviews["total"]) == 1
    assert "Card 2 of 2" in session.edited_texts()[-1]

    await feed(
        dispatcher,
        bot,
        callback_update(kb.QuizNextCB(session_id=sid).pack(), update_id=43),
    )
    assert "Card 2 of 2" in session.edited_texts()[-1]
    await feed(
        dispatcher,
        bot,
        callback_update(kb.QuizMcqCB(session_id=sid, index=1).pack(), update_id=44),
    )
    assert "Correct." in session.edited_texts()[-1]
    await feed(
        dispatcher,
        bot,
        callback_update(kb.QuizNextCB(session_id=sid).pack(), update_id=45),
    )
    assert "Session complete" in session.edited_texts()[-1]
    stored = await services.quizzes.get_session(sid)
    assert stored is not None and stored.completed_at is not None
    assert stored.answered == 2
    assert stored.correct == 1


async def test_stale_and_foreign_callbacks_are_rejected(
    dispatcher, bot, session, services, deck_factory, database
) -> None:
    deck = await deck_factory(
        title="Stale",
        cards=[qa_seed(), qa_seed("Second question about energy?")],
    )
    await feed(dispatcher, bot, message_update("/review Stale", update_id=50))
    sid = await open_session_id(services, deck.id)
    await feed(
        dispatcher,
        bot,
        callback_update(kb.QuizShowCB(session_id=sid).pack(), update_id=51),
    )
    await feed(
        dispatcher,
        bot,
        callback_update(
            kb.QuizRateCB(session_id=sid, quality=4).pack(), update_id=52
        ),
    )
    assert "Card 2 of 2" in session.edited_texts()[-1]

    await feed(
        dispatcher,
        bot,
        callback_update(
            kb.QuizRateCB(session_id=sid, quality=4).pack(), update_id=53
        ),
    )
    assert "already answered" in (session.callbacks_answered()[-1].text or "").lower()
    reviews = await database.fetch_one("SELECT COUNT(*) AS total FROM reviews")
    assert int(reviews["total"]) == 1
    stored = await services.quizzes.get_session(sid)
    assert stored is not None and stored.answered == 1

    await feed(
        dispatcher,
        bot,
        callback_update(
            kb.QuizShowCB(session_id=sid).pack(), user=OTHER_USER, update_id=54
        ),
    )
    assert "another account" in (session.callbacks_answered()[-1].text or "")
    assert session.callbacks_answered()[-1].show_alert is True


async def test_open_session_resumes_after_dispatcher_restart(
    dispatcher, bot, session, services, deck_factory, database, set_due
) -> None:
    deck = await deck_factory(
        title="Resumable",
        cards=[
            qa_seed(),
            qa_seed("What does the Calvin cycle fix?"),
            qa_seed("Where is chlorophyll found?"),
        ],
    )
    await feed(dispatcher, bot, message_update("/review Resumable", update_id=60))
    sid = await open_session_id(services, deck.id)
    await feed(
        dispatcher,
        bot,
        callback_update(kb.QuizShowCB(session_id=sid).pack(), update_id=61),
    )
    await feed(
        dispatcher,
        bot,
        callback_update(
            kb.QuizRateCB(session_id=sid, quality=4).pack(), update_id=62
        ),
    )
    assert "Card 2 of 3" in session.edited_texts()[-1]

    for card in await services.decks.deck_cards(deck.id, limit=10):
        if card.repetitions == 0:
            await set_due(card.id, NOW + timedelta(days=2))

    restarted = create_dispatcher(services)
    await feed(restarted, bot, message_update("/review Resumable", update_id=63))
    assert "Card 2 of 3" in session.sent_texts()[-1]
    sessions = await database.fetch_one("SELECT COUNT(*) AS total FROM quiz_sessions")
    assert int(sessions["total"]) == 1
    rows = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM session_items WHERE answered_at IS NOT NULL"
    )
    assert int(rows["total"]) == 1

    await feed(
        restarted,
        bot,
        callback_update(kb.QuizShowCB(session_id=sid).pack(), update_id=64),
    )
    assert "Answer" in session.edited_texts()[-1]


async def test_mode_switch_completes_stale_session(
    services, deck_factory, database
) -> None:
    deck = await deck_factory(
        title="Mode switch",
        cards=[qa_seed(), mcq_seed()],
    )
    due_step = await start_quiz(services, USER_ID, deck.id, mode="due")
    assert due_step is not None
    assert due_step.card.is_mcq is False
    stale_id = due_step.session.id

    switched = await start_quiz(services, USER_ID, deck.id, mode="mcq")
    assert switched is not None
    assert switched.session.mode == "mcq"
    assert switched.session.id != stale_id
    assert switched.card.is_mcq is True
    stale = await services.quizzes.get_session(stale_id)
    assert stale is not None
    assert stale.completed_at is not None
    open_sessions = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM quiz_sessions"
        " WHERE user_id = ? AND deck_id = ? AND completed_at IS NULL",
        (USER_ID, deck.id),
    )
    assert int(open_sessions["total"]) == 1


async def test_concurrent_start_and_rating_are_idempotent(
    services, deck_factory, database
) -> None:
    deck = await deck_factory(
        title="Race deck",
        cards=[qa_seed()],
    )
    first, second = await asyncio.gather(
        start_quiz(services, USER_ID, deck.id, mode="due"),
        start_quiz(services, USER_ID, deck.id, mode="due"),
    )
    assert first is not None
    assert second is not None
    assert first.session.id == second.session.id
    open_sessions = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM quiz_sessions"
        " WHERE user_id = ? AND deck_id = ? AND completed_at IS NULL",
        (USER_ID, deck.id),
    )
    assert int(open_sessions["total"]) == 1

    results = await asyncio.gather(
        record_rating(services, first.session.id, USER_ID, 4),
        record_rating(services, first.session.id, USER_ID, 5),
        return_exceptions=True,
    )
    successes = [item for item in results if not isinstance(item, BaseException)]
    failures = [item for item in results if isinstance(item, QuizError)]
    assert len(successes) == 1
    assert len(failures) == 1
    reviews = await database.fetch_one("SELECT COUNT(*) AS total FROM reviews")
    assert int(reviews["total"]) == 1

    store_deck = await deck_factory(
        title="Store race", cards=[qa_seed("Store race question about biology?")]
    )
    card_ids = [
        card.id for card in await services.decks.deck_cards(store_deck.id, limit=10)
    ]
    created = await asyncio.gather(
        services.quizzes.create_session(
            USER_ID, store_deck.id, "free", card_ids, services.now()
        ),
        services.quizzes.create_session(
            USER_ID, store_deck.id, "free", card_ids, services.now()
        ),
    )
    assert created[0].id == created[1].id


async def test_no_cards_due_offers_practice(
    dispatcher, bot, session, services, deck_factory
) -> None:
    deck = await deck_factory(
        title="Future deck",
        cards=[qa_seed()],
        due_at=NOW + timedelta(days=2),
    )
    await feed(dispatcher, bot, message_update("/review Future deck", update_id=70))
    text = session.sent_texts()[-1]
    assert "no cards due" in text.lower()
    last_message = session.of_type(SendMessage)[-1]
    practice = button_data(last_message.reply_markup, "Practice all cards")
    await feed(dispatcher, bot, callback_update(practice, update_id=71))
    assert "Card 1 of 1" in session.sent_texts()[-1]
    stored = await services.quizzes.open_session(USER_ID, deck.id)
    assert stored is not None
    assert stored.mode == "free"

    await feed(
        dispatcher,
        bot,
        callback_update(kb.QuizEndCB(session_id=stored.id).pack(), update_id=72),
    )
    assert "Session ended" in session.edited_texts()[-1]
    completed = await services.quizzes.get_session(stored.id)
    assert completed is not None
    assert completed.completed_at is not None
