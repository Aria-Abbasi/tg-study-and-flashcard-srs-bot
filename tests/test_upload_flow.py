"""Upload preview, pasted notes, escaping and upload validation."""

from __future__ import annotations

import asyncio
import json

import httpx

from bot import keyboards as kb
from bot.factory import create_dispatcher
from tests.conftest import (
    USER_ID,
    callback_update,
    document_update,
    feed,
    make_document,
    message_update,
)
from tests.support import NOTES


def completion(cards: list[dict]) -> httpx.Response:
    content = json.dumps({"cards": cards})
    return httpx.Response(
        200, json={"choices": [{"message": {"content": content}}]}
    )


async def test_document_upload_previews_and_creates_deck(
    dispatcher, bot, session, services
) -> None:
    await feed(dispatcher, bot, message_update("/new"))
    assert "New deck" in session.sent_texts()[-1]

    payload = NOTES.encode("utf-8")
    session.stream_payload = payload
    await feed(
        dispatcher,
        bot,
        document_update(make_document("cell biology.txt", payload), update_id=2),
    )
    texts = session.sent_texts()
    assert "Reading the document" in texts[-2]
    preview = texts[-1]
    assert "Deck preview" in preview
    assert "cell biology" in preview
    assert "Which organelle produces ATP in eukaryotic cells?" in preview
    assert "2 (1 free-response, 1 multiple-choice)" in preview
    assert await services.decks.count_decks(USER_ID) == 0

    await feed(dispatcher, bot, message_update("random text", update_id=4))
    assert "Use Create deck" in session.sent_texts()[-1]

    await feed(
        dispatcher,
        bot,
        callback_update(kb.UploadCB(action="regen").pack(), update_id=5),
    )
    assert session.callbacks_answered()[-1].text == "Cards regenerated"
    assert "Deck preview" in session.edited_texts()[-1]

    await feed(
        dispatcher,
        bot,
        callback_update(kb.UploadCB(action="create").pack(), update_id=3),
    )
    assert await services.decks.count_decks(USER_ID) == 1
    deck = (await services.decks.list_decks(USER_ID))[0]
    assert deck.title == "cell biology"
    assert deck.card_count == 2
    cards = await services.decks.deck_cards(deck.id, limit=10)
    assert {card.kind for card in cards} == {"qa", "mcq"}
    assert session.callbacks_answered()[-1].text == "Deck saved"
    assert "saved" in session.edited_texts()[-1]

    await feed(
        dispatcher,
        bot,
        callback_update(kb.UploadCB(action="create").pack(), update_id=6),
    )
    assert "expired" in (session.callbacks_answered()[-1].text or "").lower()
    assert await services.decks.count_decks(USER_ID) == 1


async def test_pasted_notes_are_escaped_and_saved(make_services, bot, session) -> None:
    cards = [
        {
            "kind": "qa",
            "question": "Is <b>bold</b> safe in generated questions?",
            "answer": "<script>alert(1)</script>",
            "explanation": "Tags must not render as HTML.",
        }
    ]
    custom = make_services(llm_handler=lambda _request: completion(cards))
    dispatcher = create_dispatcher(custom)
    await feed(dispatcher, bot, message_update("/new", update_id=10))
    notes = "Molecular biology notes\n\n" + NOTES
    await feed(dispatcher, bot, message_update(notes, update_id=11))
    preview = session.sent_texts()[-1]
    assert "Molecular biology notes" in preview
    assert "&lt;b&gt;bold&lt;/b&gt;" in preview
    assert "<b>bold</b>" not in preview
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in preview
    await feed(
        dispatcher,
        bot,
        callback_update(kb.UploadCB(action="create").pack(), update_id=12),
    )
    deck = (await custom.decks.list_decks(USER_ID))[0]
    assert deck.title == "Molecular biology notes"
    assert deck.source_name == "Pasted notes"
    assert deck.card_count == 1


async def test_concurrent_create_callbacks_claim_preview_once(
    dispatcher, bot, session, services
) -> None:
    await feed(dispatcher, bot, message_update("/new", update_id=600))
    payload = NOTES.encode("utf-8")
    session.stream_payload = payload
    await feed(
        dispatcher,
        bot,
        document_update(make_document("race upload.txt", payload), update_id=601),
    )
    assert "Deck preview" in session.sent_texts()[-1]

    create_data = kb.UploadCB(action="create").pack()
    await asyncio.gather(
        feed(dispatcher, bot, callback_update(create_data, update_id=602)),
        feed(dispatcher, bot, callback_update(create_data, update_id=603)),
    )
    assert await services.decks.count_decks(USER_ID) == 1
    answers = [answer.text or "" for answer in session.callbacks_answered()]
    assert sum("Deck saved" in text for text in answers) == 1
    assert any("expired" in text.lower() for text in answers)


async def test_upload_rejects_bad_files_and_keeps_state(
    dispatcher, bot, session, services
) -> None:
    await feed(dispatcher, bot, message_update("/new", update_id=20))
    await feed(dispatcher, bot, message_update("/unknown", update_id=27))
    assert "Finish or cancel the upload first" in session.sent_texts()[-1]
    oversized = make_document("huge.txt", b"x" * 200_001)
    await feed(dispatcher, bot, document_update(oversized, update_id=21))
    assert "larger" in session.sent_texts()[-1]

    unsupported = make_document("slides.pptx", b"binary")
    await feed(dispatcher, bot, document_update(unsupported, update_id=22))
    assert "Unsupported file type" in session.sent_texts()[-1]

    await feed(dispatcher, bot, message_update("/cancel", update_id=23))
    assert session.sent_texts()[-1] == "Cancelled."

    await feed(dispatcher, bot, message_update("/new", update_id=24))
    payload = NOTES.encode("utf-8")
    session.stream_payload = payload
    await feed(
        dispatcher,
        bot,
        document_update(make_document("valid.txt", payload), update_id=25),
    )
    assert "Deck preview" in session.sent_texts()[-1]
    assert await services.decks.count_decks(USER_ID) == 0

    await feed(
        dispatcher,
        bot,
        callback_update(kb.UploadCB(action="cancel").pack(), update_id=26),
    )
    assert session.callbacks_answered()[-1].text == "Upload cancelled"
    assert session.edited_texts()[-1] == "Cancelled."
    assert await services.decks.count_decks(USER_ID) == 0
