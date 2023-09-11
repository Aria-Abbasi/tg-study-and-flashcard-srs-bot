"""Chart rendering, mastery counts and the /stats command."""

from __future__ import annotations

from datetime import timedelta

import pytest
from aiogram.methods import EditMessageText

from analytics.charts import DeckMastery, build_daily_accuracy
from bot import keyboards as kb
from srs.sm2_engine import schedule
from tests.conftest import NOW, USER_ID, callback_update, feed, message_update
from tests.support import button_data, qa_seed

PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


async def test_mastery_counts_and_retention_chart(
    services, deck_factory, database
) -> None:
    deck = await deck_factory(
        title="Mastery deck",
        cards=[
            qa_seed("First mastery question about cells?"),
            qa_seed("Second mastery question about cells?"),
            qa_seed("Third mastery question about cells?"),
        ],
    )
    cards = await services.decks.deck_cards(deck.id, limit=10)
    for card, interval in zip(cards, (30, 21, 3), strict=True):
        await database.execute_update(
            "UPDATE cards SET interval_days = ? WHERE id = ?", (interval, card.id)
        )

    rows = await services.decks.mastery_rows(USER_ID)
    assert len(rows) == 1
    deck_id, title, mastered, total = rows[0]
    assert deck_id == deck.id
    assert title == "Mastery deck"
    assert mastered == 2
    assert total == 3
    mastery = [DeckMastery(*row) for row in rows]
    assert mastery[0].ratio == pytest.approx(2 / 3)

    points = [(NOW, 4), (NOW, 2), (NOW - timedelta(days=1), 5)]
    daily = build_daily_accuracy(points, end=NOW.date(), days=30)
    assert len(daily) == 30
    assert daily[0].accuracy is None
    assert daily[-2].total == 1
    assert daily[-2].accuracy == 1.0
    assert daily[-1].total == 2
    assert daily[-1].correct == 1
    assert daily[-1].accuracy == 0.5

    png = services.charts.render(daily, mastery).getvalue()
    assert png.startswith(PNG_MAGIC)
    assert len(png) > 1_000

    empty_png = services.charts.render([], []).getvalue()
    assert empty_png.startswith(PNG_MAGIC)


async def test_stats_command_and_refresh_with_data(
    services, dispatcher, bot, session, deck_factory
) -> None:
    await feed(dispatcher, bot, message_update("/stats", update_id=80))
    summary = session.sent_texts()[-1]
    assert "Study statistics" in summary
    assert "Reviews in the last 30 days: 0" in summary
    assert "30-day retention: 0%" in summary
    photos = session.sent_photos()
    assert len(photos) == 1
    assert photos[0].photo.data.startswith(PNG_MAGIC)
    assert photos[0].caption

    await feed(
        dispatcher,
        bot,
        callback_update(kb.StatsCB().pack(), update_id=81),
    )
    assert session.callbacks_answered()[-1].text == "Refreshed"
    assert len(session.sent_photos()) == 2

    deck = await deck_factory(title="Stats deck")
    card = (await services.decks.deck_cards(deck.id, limit=1))[0]
    outcome = schedule(card.srs_state, 5, services.now())
    await services.cards.record_review(card, outcome, 5, services.now())

    await feed(
        dispatcher,
        bot,
        callback_update(kb.StatsCB().pack(), update_id=82),
    )
    refreshed = session.edited_texts()[-1]
    assert "Reviews in the last 30 days: 1" in refreshed
    assert "30-day retention: 100%" in refreshed
    assert "cards: 2" in refreshed
    assert len(session.sent_photos()) == 3
    refresh_markup = session.of_type(EditMessageText)[-1].reply_markup
    assert button_data(refresh_markup, "Refresh") == kb.StatsCB().pack()
