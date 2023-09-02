"""Typed callback-data factories and inline keyboard builders."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder

from db.models import Card, Deck


class DeckOpenCB(CallbackData, prefix="deck"):
    action: Literal["open"] = "open"
    deck_id: str


class DeckPageCB(CallbackData, prefix="deck"):
    action: Literal["page"] = "page"
    page: int


class DeckCardsCB(CallbackData, prefix="deck"):
    action: Literal["cards"] = "cards"
    deck_id: str
    page: int = 0


class DeckDeleteCB(CallbackData, prefix="deck"):
    action: Literal["delete"] = "delete"
    deck_id: str


class CardDeleteCB(CallbackData, prefix="card"):
    action: Literal["delete"] = "delete"
    card_id: str


class DeletePageCB(CallbackData, prefix="delete"):
    action: Literal["page"] = "page"
    page: int


class UploadCB(CallbackData, prefix="upload"):
    action: Literal["create", "regen", "cancel"]


class ConfirmCB(CallbackData, prefix="confirm"):
    action: Literal["yes", "no"]


class StatsCB(CallbackData, prefix="stats"):
    action: Literal["refresh"] = "refresh"


class QuizShowCB(CallbackData, prefix="quiz"):
    action: Literal["show"] = "show"
    session_id: str


class QuizRateCB(CallbackData, prefix="quiz"):
    action: Literal["rate"] = "rate"
    session_id: str
    quality: int


class QuizMcqCB(CallbackData, prefix="quiz"):
    action: Literal["mcq"] = "mcq"
    session_id: str
    index: int


class QuizNextCB(CallbackData, prefix="quiz"):
    action: Literal["next"] = "next"
    session_id: str


class QuizEndCB(CallbackData, prefix="quiz"):
    action: Literal["end"] = "end"
    session_id: str


class QuizStartCB(CallbackData, prefix="quiz"):
    action: Literal["start"] = "start"
    deck_id: str
    mode: Literal["due", "free", "mcq"] = "due"


def _button(text: str, callback_data: str) -> InlineKeyboardButton:
    return InlineKeyboardButton(text=text, callback_data=callback_data)


def preview_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Create deck", callback_data=UploadCB(action="create").pack())
    builder.button(text="Regenerate", callback_data=UploadCB(action="regen").pack())
    builder.button(text="Cancel", callback_data=UploadCB(action="cancel").pack())
    builder.adjust(2, 1)
    return builder.as_markup()


def decks_list_keyboard(
    decks: Sequence[Deck],
    due: dict[str, int],
    page: int,
    pages: int,
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for deck in decks:
        due_count = due.get(deck.id, 0)
        label = deck.title if len(deck.title) <= 30 else f"{deck.title[:27]}..."
        builder.button(
            text=f"{label} · {due_count} due",
            callback_data=DeckOpenCB(deck_id=deck.id).pack(),
        )
    builder.adjust(1)
    navigation: list[InlineKeyboardButton] = []
    if page > 0:
        navigation.append(_button("‹ Previous", DeckPageCB(page=page - 1).pack()))
    if page + 1 < pages:
        navigation.append(_button("Next ›", DeckPageCB(page=page + 1).pack()))
    if navigation:
        builder.row(*navigation)
    return builder.as_markup()


def deck_detail_keyboard(
    deck_id: str, due_count: int, *, has_cards: bool = True
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if has_cards:
        if due_count > 0:
            builder.button(
                text=f"Review due ({due_count})",
                callback_data=QuizStartCB(deck_id=deck_id, mode="due").pack(),
            )
        else:
            builder.button(
                text="Practice all",
                callback_data=QuizStartCB(deck_id=deck_id, mode="free").pack(),
            )
    builder.button(
        text="Browse cards", callback_data=DeckCardsCB(deck_id=deck_id, page=0).pack()
    )
    builder.button(
        text="MCQ drill",
        callback_data=QuizStartCB(deck_id=deck_id, mode="mcq").pack(),
    )
    builder.button(text="Delete deck", callback_data=DeckDeleteCB(deck_id=deck_id).pack())
    builder.button(text="All decks", callback_data=DeckPageCB(page=0).pack())
    builder.adjust(1)
    return builder.as_markup()


def deck_cards_keyboard(
    deck_id: str, cards: Sequence[Card], page: int, pages: int, offset: int
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for number, card in enumerate(cards, start=offset + 1):
        builder.button(
            text=f"Delete card {number}",
            callback_data=CardDeleteCB(card_id=card.id).pack(),
        )
    builder.adjust(1)
    navigation: list[InlineKeyboardButton] = []
    if page > 0:
        navigation.append(
            _button("‹ Previous", DeckCardsCB(deck_id=deck_id, page=page - 1).pack())
        )
    if page + 1 < pages:
        navigation.append(_button("Next ›", DeckCardsCB(deck_id=deck_id, page=page + 1).pack()))
    if navigation:
        builder.row(*navigation)
    builder.row(_button("Back to deck", DeckOpenCB(deck_id=deck_id).pack()))
    return builder.as_markup()


def delete_decks_keyboard(
    decks: Sequence[Deck], page: int, pages: int
) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for deck in decks:
        label = deck.title if len(deck.title) <= 34 else f"{deck.title[:31]}..."
        builder.button(text=label, callback_data=DeckDeleteCB(deck_id=deck.id).pack())
    builder.adjust(1)
    navigation: list[InlineKeyboardButton] = []
    if page > 0:
        navigation.append(_button("‹ Previous", DeletePageCB(page=page - 1).pack()))
    if page + 1 < pages:
        navigation.append(_button("Next ›", DeletePageCB(page=page + 1).pack()))
    if navigation:
        builder.row(*navigation)
    builder.row(_button("All decks", DeckPageCB(page=0).pack()))
    return builder.as_markup()


def confirm_delete_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Yes, delete", callback_data=ConfirmCB(action="yes").pack())
    builder.button(text="Cancel", callback_data=ConfirmCB(action="no").pack())
    builder.adjust(2)
    return builder.as_markup()


def back_to_cards_keyboard(deck_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Back to cards",
        callback_data=DeckCardsCB(deck_id=deck_id, page=0).pack(),
    )
    builder.adjust(1)
    return builder.as_markup()


def back_to_decks_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="All decks", callback_data=DeckPageCB(page=0).pack())
    builder.adjust(1)
    return builder.as_markup()


def question_keyboard(session_id: str, *, is_mcq: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    if is_mcq:
        for index, letter in enumerate(("A", "B", "C", "D")):
            builder.button(
                text=letter,
                callback_data=QuizMcqCB(session_id=session_id, index=index).pack(),
            )
        builder.adjust(2)
    else:
        builder.button(text="Show answer", callback_data=QuizShowCB(session_id=session_id).pack())
        builder.adjust(1)
    return builder.as_markup()


def rating_keyboard(session_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for quality, label in ((2, "Again"), (3, "Hard"), (4, "Good"), (5, "Easy")):
        builder.button(
            text=label,
            callback_data=QuizRateCB(session_id=session_id, quality=quality).pack(),
        )
    builder.adjust(4)
    return builder.as_markup()


def mcq_feedback_keyboard(session_id: str, *, last_card: bool) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="See results" if last_card else "Next card",
        callback_data=QuizNextCB(session_id=session_id).pack(),
    )
    builder.button(
        text="End session",
        callback_data=QuizEndCB(session_id=session_id).pack(),
    )
    builder.adjust(2)
    return builder.as_markup()


def session_summary_keyboard(deck_id: str, mode: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Review again",
        callback_data=QuizStartCB(deck_id=deck_id, mode=mode).pack(),
    )
    builder.button(text="All decks", callback_data=DeckPageCB(page=0).pack())
    builder.adjust(2)
    return builder.as_markup()


def due_overview_keyboard(rows: Sequence[tuple[Deck, int]]) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    for deck, _due in rows:
        label = deck.title if len(deck.title) <= 30 else f"{deck.title[:27]}..."
        builder.button(
            text=f"Review {label}",
            callback_data=QuizStartCB(deck_id=deck.id, mode="due").pack(),
        )
    builder.adjust(1)
    builder.row(_button("All decks", DeckPageCB(page=0).pack()))
    return builder.as_markup()


def no_due_keyboard(deck_id: str) -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(
        text="Practice all cards",
        callback_data=QuizStartCB(deck_id=deck_id, mode="free").pack(),
    )
    builder.button(text="Back to deck", callback_data=DeckOpenCB(deck_id=deck_id).pack())
    builder.adjust(1)
    return builder.as_markup()


def stats_keyboard() -> InlineKeyboardMarkup:
    builder = InlineKeyboardBuilder()
    builder.button(text="Refresh", callback_data=StatsCB().pack())
    builder.adjust(1)
    return builder.as_markup()
