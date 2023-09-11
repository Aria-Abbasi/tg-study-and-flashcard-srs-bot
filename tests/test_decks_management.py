"""Deck pagination, browsing, card deletion and deck deletion."""

from __future__ import annotations

from aiogram.methods import EditMessageText, SendMessage

from bot import keyboards as kb
from tests.conftest import USER_ID, callback_update, feed, message_update
from tests.support import button_data, keyboard_labels, qa_seed


async def test_decks_pagination_bounds_and_detail(
    dispatcher, bot, session, services, deck_factory
) -> None:
    decks = []
    for index in range(7):
        decks.append(await deck_factory(title=f"Deck number {index}"))

    await feed(dispatcher, bot, message_update("/decks", update_id=90))
    first_page = session.sent_texts()[-1]
    assert "page 1/2" in first_page
    markup = session.of_type(SendMessage)[-1].reply_markup
    labels = keyboard_labels(markup)
    assert any(label.startswith("Deck number") for label in labels)
    assert "Next ›" in labels

    await feed(
        dispatcher,
        bot,
        callback_update(button_data(markup, "Next ›"), update_id=91),
    )
    assert "page 2/2" in session.edited_texts()[-1]
    second_page_markup = session.of_type(EditMessageText)[-1].reply_markup
    assert "‹ Previous" in keyboard_labels(second_page_markup)

    await feed(
        dispatcher,
        bot,
        callback_update(button_data(second_page_markup, "‹ Previous"), update_id=92),
    )
    assert "page 1/2" in session.edited_texts()[-1]

    await feed(
        dispatcher,
        bot,
        callback_update(kb.DeckPageCB(page=99).pack(), update_id=93),
    )
    assert "page 2/2" in session.edited_texts()[-1]

    await feed(dispatcher, bot, message_update("/due", update_id=94))
    due_text = session.sent_texts()[-1]
    assert "Due now" in due_text
    assert await services.cards.total_due(USER_ID, services.now()) == 14
    await feed(dispatcher, bot, message_update("/review", update_id=95))
    assert "Due now" in session.sent_texts()[-1]

    newest = decks[-1]
    await feed(
        dispatcher,
        bot,
        callback_update(kb.DeckOpenCB(deck_id=newest.id).pack(), update_id=96),
    )
    detail = session.edited_texts()[-1]
    assert newest.title in detail
    assert "Due now: 2" in detail
    detail_markup = session.of_type(EditMessageText)[-1].reply_markup
    detail_labels = keyboard_labels(detail_markup)
    assert any(label.startswith("Review due") for label in detail_labels)
    assert "Browse cards" in detail_labels
    assert "MCQ drill" in detail_labels
    assert "Delete deck" in detail_labels

    await feed(
        dispatcher,
        bot,
        callback_update(button_data(detail_markup, "MCQ drill"), update_id=96),
    )
    assert "no multiple-choice cards" in session.sent_texts()[-1]

    await feed(
        dispatcher,
        bot,
        callback_update(button_data(detail_markup, "Review due"), update_id=97),
    )
    assert "Card 1 of 2" in session.sent_texts()[-1]
    assert session.callbacks_answered()[-1].text == "Starting review"


async def test_card_browser_pagination_and_delete(
    dispatcher, bot, session, services, deck_factory
) -> None:
    deck = await deck_factory(
        title="Browser",
        cards=[
            qa_seed(f"Browser question number {index} about cells?")
            for index in range(7)
        ],
    )
    await feed(
        dispatcher,
        bot,
        callback_update(kb.DeckCardsCB(deck_id=deck.id, page=0).pack(), update_id=100),
    )
    browser = session.edited_texts()[-1]
    assert "cards 1/2" in browser
    assert "Browser question number 0 about cells?" in browser
    markup = session.of_type(EditMessageText)[-1].reply_markup
    assert "Delete card 1" in keyboard_labels(markup)
    assert "Next ›" in keyboard_labels(markup)

    await feed(
        dispatcher,
        bot,
        callback_update(button_data(markup, "Next ›"), update_id=101),
    )
    assert "cards 2/2" in session.edited_texts()[-1]
    second_page = session.of_type(EditMessageText)[-1].reply_markup
    assert "Delete card 6" in keyboard_labels(second_page)
    await feed(
        dispatcher,
        bot,
        callback_update(button_data(second_page, "‹ Previous"), update_id=102),
    )
    assert "cards 1/2" in session.edited_texts()[-1]

    markup = session.of_type(EditMessageText)[-1].reply_markup
    await feed(
        dispatcher,
        bot,
        callback_update(button_data(markup, "Delete card 1"), update_id=103),
    )
    assert "Delete this card?" in session.edited_texts()[-1]
    await feed(
        dispatcher,
        bot,
        callback_update(kb.ConfirmCB(action="no").pack(), update_id=104),
    )
    assert "Deletion cancelled" in session.edited_texts()[-1]
    assert await services.decks.count_deck_cards(deck.id) == 7

    await feed(
        dispatcher,
        bot,
        callback_update(kb.DeckCardsCB(deck_id=deck.id, page=0).pack(), update_id=105),
    )
    markup = session.of_type(EditMessageText)[-1].reply_markup
    await feed(
        dispatcher,
        bot,
        callback_update(button_data(markup, "Delete card 1"), update_id=106),
    )
    await feed(
        dispatcher,
        bot,
        callback_update(kb.ConfirmCB(action="yes").pack(), update_id=107),
    )
    assert "Card deleted" in session.edited_texts()[-1]
    assert await services.decks.count_deck_cards(deck.id) == 6
    refreshed = await services.decks.get_deck(deck.id)
    assert refreshed is not None
    assert refreshed.card_count == 6


async def test_delete_command_pagination_and_confirmation(
    dispatcher, bot, session, services, deck_factory, database
) -> None:
    first = await deck_factory(title="Delete me")
    for index in range(6):
        await deck_factory(title=f"Keep {index}")

    await feed(dispatcher, bot, message_update("/delete", update_id=110))
    listing = session.sent_texts()[-1]
    assert "Delete deck" in listing
    assert "page 1/2" in listing
    markup = session.of_type(SendMessage)[-1].reply_markup
    labels = keyboard_labels(markup)
    assert "Keep 5" in labels
    assert "Delete me" not in labels
    assert "Next ›" in labels

    await feed(
        dispatcher,
        bot,
        callback_update(button_data(markup, "Next ›"), update_id=111),
    )
    assert "page 2/2" in session.edited_texts()[-1]
    second_page = session.of_type(EditMessageText)[-1].reply_markup
    assert "Delete me" in keyboard_labels(second_page)
    assert "‹ Previous" in keyboard_labels(second_page)

    await feed(
        dispatcher,
        bot,
        callback_update(button_data(second_page, "‹ Previous"), update_id=112),
    )
    assert "page 1/2" in session.edited_texts()[-1]

    await feed(
        dispatcher,
        bot,
        callback_update(kb.DeletePageCB(page=1).pack(), update_id=113),
    )
    assert "page 2/2" in session.edited_texts()[-1]
    markup = session.of_type(EditMessageText)[-1].reply_markup

    await feed(
        dispatcher,
        bot,
        callback_update(button_data(markup, "Delete me"), update_id=114),
    )
    confirmation = session.edited_texts()[-1]
    assert "Delete this deck?" in confirmation
    assert "cannot be undone" in confirmation

    await feed(
        dispatcher,
        bot,
        callback_update(kb.ConfirmCB(action="yes").pack(), update_id=115),
    )
    assert "Delete me" in session.edited_texts()[-1]
    assert "deleted." in session.edited_texts()[-1]
    assert await services.decks.get_deck(first.id) is None
    assert await services.decks.count_decks(USER_ID) == 6
    orphan_cards = await database.fetch_one(
        "SELECT COUNT(*) AS total FROM cards WHERE deck_id = ?", (first.id,)
    )
    assert int(orphan_cards["total"]) == 0

    await feed(
        dispatcher,
        bot,
        callback_update(kb.ConfirmCB(action="yes").pack(), update_id=116),
    )
    assert "Nothing is waiting for confirmation" in (
        session.callbacks_answered()[-1].text or ""
    )
