"""Document upload, deck browsing and destructive actions."""

from __future__ import annotations

import asyncio
import logging
import re
from math import ceil
from pathlib import Path

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message
from pydantic import ValidationError

from bot import keyboards as kb
from bot.services import Services
from bot.states import UploadDocument
from bot.texts import (
    CANCELLED_TEXT,
    NO_DECKS_TEXT,
    card_deleted_text,
    confirm_card_delete_text,
    confirm_deck_delete_text,
    deck_cards_text,
    deck_created_text,
    deck_deleted_text,
    deck_detail_text,
    decks_list_text,
    delete_cancelled_text,
    new_upload_prompt,
    preview_text,
    processing_text,
    upload_failed_text,
)
from bot.ui import edit_message, safe_answer
from db.deck_store import CARD_PAGE_SIZE, DECK_PAGE_SIZE
from db.models import CardSeed, Deck
from nlp.card_generator import (
    SUPPORTED_SUFFIXES,
    CardGenerationError,
    DocumentError,
    DocumentText,
    GeneratedCard,
    chunk_text,
    document_from_text,
    extract_text,
)

logger = logging.getLogger(__name__)


def _title_from_filename(filename: str) -> str:
    stem = Path(filename).stem
    cleaned = " ".join(re.sub(r"[_\-.]+", " ", stem).split())
    return (cleaned or "Untitled deck")[:80]


def _title_from_notes(text: str) -> str:
    for raw_line in text.splitlines():
        line = raw_line.strip().lstrip("#").strip()
        if line:
            return line[:80]
    return "Pasted notes"


def _preview_state(document: DocumentText, title: str, cards: list[GeneratedCard]) -> dict:
    return {
        "preview": {
            "title": title,
            "source_name": document.filename,
            "cards": [card.model_dump() for card in cards],
        },
        "source_document": {
            "filename": document.filename,
            "text": document.text,
            "page_count": document.page_count,
            "source_type": document.source_type,
        },
    }


async def _preview_from_document(
    message: Message,
    state: FSMContext,
    services: Services,
    document: DocumentText,
    title: str,
) -> None:
    try:
        cards = await services.generator.generate(
            document, services.settings.max_cards_per_document
        )
    except CardGenerationError as exc:
        await message.answer(upload_failed_text(str(exc)))
        return
    await state.set_state(UploadDocument.preview)
    await state.update_data(**_preview_state(document, title, cards))
    await message.answer(
        preview_text(title, document.filename, cards), reply_markup=kb.preview_keyboard()
    )


async def _deck_page(
    services: Services, user_id: int, page: int
) -> tuple[str, object | None]:
    total = await services.decks.count_decks(user_id)
    pages = max(1, ceil(total / DECK_PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    decks = await services.decks.list_decks(
        user_id, limit=DECK_PAGE_SIZE, offset=page * DECK_PAGE_SIZE
    )
    due = await services.decks.due_counts(user_id, services.now())
    if not decks:
        return NO_DECKS_TEXT, None
    return (
        decks_list_text(decks, due, page, pages),
        kb.decks_list_keyboard(decks, due, page, pages),
    )


async def _deck_detail(
    services: Services, user_id: int, deck_id: str
) -> tuple[Deck, str, object] | None:
    deck = await services.decks.get_deck(deck_id, user_id)
    if deck is None:
        return None
    due = (await services.decks.due_counts(user_id, services.now())).get(deck.id, 0)
    mastery = await services.decks.mastery_rows(user_id)
    mastered = next((row[2] for row in mastery if row[0] == deck.id), 0)
    return (
        deck,
        deck_detail_text(deck, due, mastered),
        kb.deck_detail_keyboard(deck.id, due, has_cards=deck.card_count > 0),
    )


async def _delete_page(
    services: Services, user_id: int, page: int
) -> tuple[str, object] | None:
    total = await services.decks.count_decks(user_id)
    if total == 0:
        return None
    pages = max(1, ceil(total / DECK_PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    decks = await services.decks.list_decks(
        user_id, limit=DECK_PAGE_SIZE, offset=page * DECK_PAGE_SIZE
    )
    text = (
        "<b>Delete deck</b>\n\n"
        f"Choose a deck on page {page + 1}/{pages}. You will be asked to confirm."
    )
    return text, kb.delete_decks_keyboard(decks, page, pages)


async def new_command(message: Message, state: FSMContext, services: Services) -> None:
    await state.set_state(UploadDocument.waiting_file)
    await message.answer(
        new_upload_prompt(
            services.settings.max_upload_bytes,
            services.settings.max_cards_per_document,
        )
    )


async def document_received(
    message: Message, bot: Bot, state: FSMContext, services: Services
) -> None:
    document = message.document
    if document is None:
        await message.answer(upload_failed_text("That message had no file attached."))
        return
    filename = document.file_name or f"{document.file_unique_id}.txt"
    suffix = Path(filename).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        supported = ", ".join(sorted(SUPPORTED_SUFFIXES))
        await message.answer(
            upload_failed_text(f"Unsupported file type {suffix or '(none)'}. Send: {supported}")
        )
        return
    if (
        document.file_size is not None
        and document.file_size > services.settings.max_upload_bytes
    ):
        await message.answer(
            upload_failed_text(
                f"The file is larger than the {services.settings.max_upload_bytes} byte "
                "upload limit."
            )
        )
        return
    await message.answer(processing_text())
    try:
        buffer = await bot.download(document)
    except TelegramAPIError:
        logger.warning("document_download_failed", extra={"suffix": suffix})
        await message.answer(upload_failed_text("The file could not be downloaded."))
        return
    payload = buffer.getvalue() if buffer is not None else b""
    try:
        document_text = await asyncio.to_thread(
            extract_text, filename, payload, max_bytes=services.settings.max_upload_bytes
        )
    except DocumentError as exc:
        await message.answer(upload_failed_text(str(exc)))
        return
    await _preview_from_document(
        message, state, services, document_text, _title_from_filename(filename)
    )


async def notes_received(
    message: Message, state: FSMContext, services: Services
) -> None:
    text = message.text or ""
    if text.startswith("/"):
        await message.answer(
            "Finish or cancel the upload first with /cancel, then use that command."
        )
        return
    try:
        document = document_from_text(text)
    except DocumentError as exc:
        await message.answer(upload_failed_text(str(exc)))
        return
    await message.answer(processing_text())
    await _preview_from_document(
        message, state, services, document, _title_from_notes(text)
    )


async def preview_reminder(message: Message) -> None:
    await message.answer(
        "Use Create deck, Regenerate or Cancel on the preview above, or send /cancel."
    )


async def create_from_preview(
    callback: CallbackQuery,
    callback_data: kb.UploadCB,
    state: FSMContext,
    services: Services,
) -> None:
    async with services.operation_lock(f"upload:{callback.from_user.id}"):
        data = await state.get_data()
        preview = data.get("preview")
        if not isinstance(preview, dict):
            await safe_answer(
                callback, "This preview expired. Send the file again.", show_alert=True
            )
            await state.clear()
            return
        # Claim the preview before the insert so a double tap cannot save it twice.
        await state.update_data(preview=None)
        try:
            cards = [
                GeneratedCard.model_validate(entry) for entry in preview.get("cards", [])
            ]
        except (ValidationError, TypeError):
            await safe_answer(
                callback, "This preview expired. Send the file again.", show_alert=True
            )
            await state.clear()
            return
        if not cards:
            await safe_answer(callback, "This preview has no cards.", show_alert=True)
            await state.clear()
            return
        seeds = [
            CardSeed(
                question=card.question,
                answer=card.answer,
                explanation=card.explanation,
                kind=card.kind,
                options=tuple(card.options) if card.options else None,
                correct_index=card.correct_index,
            )
            for card in cards
        ]
        await state.set_state(UploadDocument.creating)
        deck = await services.decks.create_deck(
            callback.from_user.id,
            str(preview.get("title") or "Untitled deck"),
            str(preview.get("source_name") or "pasted notes"),
            seeds,
            services.now(),
        )
    await state.clear()
    await safe_answer(callback, "Deck saved")
    if isinstance(callback.message, Message):
        await edit_message(
            callback.message,
            deck_created_text(deck),
            reply_markup=kb.deck_detail_keyboard(
                deck.id, deck.card_count, has_cards=True
            ),
        )


async def regenerate_preview(
    callback: CallbackQuery,
    callback_data: kb.UploadCB,
    state: FSMContext,
    services: Services,
) -> None:
    data = await state.get_data()
    preview = data.get("preview")
    source = data.get("source_document")
    if not isinstance(preview, dict) or not isinstance(source, dict):
        await safe_answer(callback, "This preview expired. Send the file again.", show_alert=True)
        await state.clear()
        return
    text = str(source.get("text") or "")
    document = DocumentText(
        filename=str(source.get("filename") or "Document"),
        text=text,
        page_count=int(source.get("page_count") or 1),
        source_type=str(source.get("source_type") or "text"),
        chunks=tuple(chunk_text(text)),
    )
    try:
        cards = await services.generator.generate(
            document, services.settings.max_cards_per_document
        )
    except CardGenerationError as exc:
        await safe_answer(callback, "Regeneration failed", show_alert=True)
        if isinstance(callback.message, Message):
            await edit_message(callback.message, upload_failed_text(str(exc)))
        return
    title = str(preview.get("title") or "Untitled deck")
    await state.update_data(**_preview_state(document, title, cards))
    await safe_answer(callback, "Cards regenerated")
    if isinstance(callback.message, Message):
        await edit_message(
            callback.message,
            preview_text(title, document.filename, cards),
            reply_markup=kb.preview_keyboard(),
        )


async def cancel_preview(
    callback: CallbackQuery,
    callback_data: kb.UploadCB,
    state: FSMContext,
) -> None:
    await state.clear()
    await safe_answer(callback, "Upload cancelled")
    if isinstance(callback.message, Message):
        await edit_message(callback.message, CANCELLED_TEXT)


async def decks_command(message: Message, services: Services) -> None:
    text, markup = await _deck_page(services, message.from_user.id, 0)
    await message.answer(text, reply_markup=markup)


async def decks_page(
    callback: CallbackQuery, callback_data: kb.DeckPageCB, services: Services
) -> None:
    text, markup = await _deck_page(services, callback.from_user.id, callback_data.page)
    await safe_answer(callback, None)
    if isinstance(callback.message, Message):
        await edit_message(callback.message, text, reply_markup=markup)


async def open_deck(
    callback: CallbackQuery, callback_data: kb.DeckOpenCB, services: Services
) -> None:
    detail = await _deck_detail(services, callback.from_user.id, callback_data.deck_id)
    if detail is None:
        await safe_answer(callback, "That deck is no longer available.", show_alert=True)
        return
    _deck, text, markup = detail
    await safe_answer(callback, None)
    if isinstance(callback.message, Message):
        await edit_message(callback.message, text, reply_markup=markup)


async def browse_cards(
    callback: CallbackQuery, callback_data: kb.DeckCardsCB, services: Services
) -> None:
    deck = await services.decks.get_deck(callback_data.deck_id, callback.from_user.id)
    if deck is None:
        await safe_answer(callback, "That deck is no longer available.", show_alert=True)
        return
    await safe_answer(callback, None)
    if not isinstance(callback.message, Message):
        return
    await _edit_card_page(
        callback.message, services, callback.from_user.id, deck, callback_data.page
    )


async def _edit_card_page(
    message: Message,
    services: Services,
    user_id: int,
    deck: Deck,
    page: int,
) -> None:
    total = await services.decks.count_deck_cards(deck.id)
    pages = max(1, ceil(total / CARD_PAGE_SIZE))
    page = min(max(page, 0), pages - 1)
    offset = page * CARD_PAGE_SIZE
    cards = await services.decks.deck_cards(deck.id, limit=CARD_PAGE_SIZE, offset=offset)
    await edit_message(
        message,
        deck_cards_text(deck, cards, page, pages, offset),
        reply_markup=kb.deck_cards_keyboard(deck.id, cards, page, pages, offset),
    )


async def ask_card_delete(
    callback: CallbackQuery,
    callback_data: kb.CardDeleteCB,
    state: FSMContext,
    services: Services,
) -> None:
    card = await services.cards.get_card(callback_data.card_id)
    if card is None:
        await safe_answer(callback, "That card is already gone.", show_alert=True)
        return
    deck = await services.decks.get_deck(card.deck_id, callback.from_user.id)
    if deck is None:
        await safe_answer(callback, "That deck is no longer available.", show_alert=True)
        return
    await state.update_data(
        pending_delete={"kind": "card", "card_id": card.id, "deck_id": deck.id}
    )
    await safe_answer(callback, "Confirm deletion")
    if isinstance(callback.message, Message):
        await edit_message(
            callback.message,
            confirm_card_delete_text(card),
            reply_markup=kb.confirm_delete_keyboard(),
        )


async def ask_deck_delete(
    callback: CallbackQuery,
    callback_data: kb.DeckDeleteCB,
    state: FSMContext,
    services: Services,
) -> None:
    deck = await services.decks.get_deck(callback_data.deck_id, callback.from_user.id)
    if deck is None:
        await safe_answer(callback, "That deck is no longer available.", show_alert=True)
        return
    await state.update_data(pending_delete={"kind": "deck", "deck_id": deck.id})
    await safe_answer(callback, "Confirm deletion")
    if isinstance(callback.message, Message):
        await edit_message(
            callback.message,
            confirm_deck_delete_text(deck),
            reply_markup=kb.confirm_delete_keyboard(),
        )


async def confirm_delete(
    callback: CallbackQuery,
    callback_data: kb.ConfirmCB,
    state: FSMContext,
    services: Services,
) -> None:
    data = await state.get_data()
    pending = data.get("pending_delete")
    if not isinstance(pending, dict):
        await safe_answer(callback, "Nothing is waiting for confirmation.")
        return
    user_id = callback.from_user.id
    kind = str(pending.get("kind"))
    deck_id = str(pending.get("deck_id") or "")
    await state.update_data(pending_delete=None)

    if callback_data.action == "no":
        await safe_answer(callback, "Cancelled")
        if isinstance(callback.message, Message):
            markup = (
                kb.back_to_cards_keyboard(deck_id)
                if kind == "card" and deck_id
                else kb.back_to_decks_keyboard()
            )
            await edit_message(callback.message, delete_cancelled_text(), reply_markup=markup)
        return

    if kind == "card":
        card_id = str(pending.get("card_id") or "")
        deleted = await services.decks.delete_card(deck_id, card_id, user_id)
        if not deleted:
            await safe_answer(callback, "That card is already gone.", show_alert=True)
            return
        deck = await services.decks.get_deck(deck_id, user_id)
        due = (await services.decks.due_counts(user_id, services.now())).get(deck_id, 0)
        await safe_answer(callback, "Card deleted")
        if deck is not None and isinstance(callback.message, Message):
            await edit_message(
                callback.message,
                card_deleted_text(deck),
                reply_markup=kb.deck_detail_keyboard(
                    deck.id, due, has_cards=deck.card_count > 0
                ),
            )
        return

    deck = await services.decks.get_deck(deck_id, user_id)
    if deck is None:
        await safe_answer(callback, "That deck is already gone.", show_alert=True)
        return
    title = deck.title
    deleted = await services.decks.delete_deck(deck_id, user_id)
    if not deleted:
        await safe_answer(callback, "That deck is already gone.", show_alert=True)
        return
    await safe_answer(callback, "Deck deleted")
    if isinstance(callback.message, Message):
        await edit_message(
            callback.message,
            deck_deleted_text(title),
            reply_markup=kb.back_to_decks_keyboard(),
        )


async def delete_command(message: Message, services: Services) -> None:
    payload = await _delete_page(services, message.from_user.id, 0)
    if payload is None:
        await message.answer(NO_DECKS_TEXT)
        return
    text, markup = payload
    await message.answer(text, reply_markup=markup)


async def delete_page(
    callback: CallbackQuery, callback_data: kb.DeletePageCB, services: Services
) -> None:
    payload = await _delete_page(services, callback.from_user.id, callback_data.page)
    await safe_answer(callback, None)
    if payload is None or not isinstance(callback.message, Message):
        return
    text, markup = payload
    await edit_message(callback.message, text, reply_markup=markup)



def build_router() -> Router:
    router = Router()
    router.message.register(new_command, Command("new"))
    router.message.register(
        document_received, UploadDocument.waiting_file, F.document
    )
    router.message.register(notes_received, UploadDocument.waiting_file, F.text)
    router.message.register(preview_reminder, UploadDocument.preview)
    router.callback_query.register(
        create_from_preview, kb.UploadCB.filter(F.action == "create")
    )
    router.callback_query.register(
        regenerate_preview, kb.UploadCB.filter(F.action == "regen")
    )
    router.callback_query.register(
        cancel_preview, kb.UploadCB.filter(F.action == "cancel")
    )
    router.message.register(decks_command, Command("decks"))
    router.callback_query.register(decks_page, kb.DeckPageCB.filter())
    router.callback_query.register(open_deck, kb.DeckOpenCB.filter())
    router.callback_query.register(browse_cards, kb.DeckCardsCB.filter())
    router.callback_query.register(ask_card_delete, kb.CardDeleteCB.filter())
    router.callback_query.register(ask_deck_delete, kb.DeckDeleteCB.filter())
    router.callback_query.register(confirm_delete, kb.ConfirmCB.filter())
    router.message.register(delete_command, Command("delete"))
    router.callback_query.register(delete_page, kb.DeletePageCB.filter())
    return router
