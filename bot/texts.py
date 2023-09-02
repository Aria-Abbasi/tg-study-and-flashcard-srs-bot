"""User-facing copy. Every dynamic value is HTML-escaped here."""

from __future__ import annotations

import html
from collections.abc import Sequence

from db.models import Card, Deck, QuizSession
from nlp.card_generator import GeneratedCard
from srs.sm2_engine import RATING_LABELS
from time_utils import humanise_interval

ANSWER_PREVIEW_CHARS = 320
DUE_OVERVIEW_LIMIT = 8
REMINDER_DECK_LIMIT = 8


def clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return f"{text[: limit - 3].rstrip()}..."


def safe(value: str, limit: int = 1_200) -> str:
    return html.escape(clip(value, limit), quote=False)


WELCOME_TEXT = (
    "<b>Study cards that remember you</b>\n\n"
    "Send a lecture PDF, Markdown file or pasted notes and I will draft Q&amp;A and "
    "multiple-choice flashcards. Every answer is scheduled with the SM-2 algorithm, "
    "so cards return exactly when you are about to forget them.\n\n"
    "Commands:\n"
    "/new - create a deck from a document\n"
    "/decks - browse and review decks\n"
    "/review - start a due review\n"
    "/due - see what is due today\n"
    "/stats - retention chart and deck mastery\n"
    "/help - full command reference\n"
    "/cancel - abort the current step"
)

HELP_TEXT = (
    "<b>Command reference</b>\n\n"
    "/new &lt;file or pasted notes&gt; - extract text, draft cards, preview, then save.\n"
    "/decks - paginated deck list with due counts.\n"
    "/review - due overview, or /review &lt;deck name&gt; to start one deck.\n"
    "/due - decks with cards due right now.\n"
    "/stats - text summary plus a retention and mastery PNG.\n"
    "/delete - delete a deck after confirmation.\n"
    "/cancel - leave the current upload or quiz step.\n\n"
    "Quiz ratings: Again, Hard, Good and Easy map to SM-2 qualities 2-5. "
    "A failed card returns tomorrow; successful cards climb 1 day, 6 days, then "
    "interval x ease factor."
)

DENIED_TEXT = "This bot is private. Ask the operator to add your Telegram account to the allowlist."

ERROR_TEXT = "Something went wrong while handling that. Try again, or use /cancel to reset."

EXPIRED_TEXT = "This action has expired. Open /decks and start again."

UNKNOWN_TEXT = "I did not understand that. Use /help to see the commands."

CANCELLED_TEXT = "Cancelled."

NOTHING_TO_CANCEL_TEXT = "There is nothing to cancel right now."

NO_DECKS_TEXT = (
    "You have no decks yet. Send /new and upload a PDF, Markdown file or pasted notes."
)


def new_upload_prompt(max_bytes: int, max_cards: int) -> str:
    limit_mb = max_bytes / (1024 * 1024)
    return (
        "<b>New deck</b>\n\n"
        "Send a PDF, Markdown or TXT file, or paste your notes as a message.\n"
        f"Limits: {limit_mb:.1f} MB per file and {max_cards} cards per deck.\n"
        "I read the text locally, then draft the cards with your configured model. "
        "If the model is unavailable I fall back to fill-in-the-blank cards from the text.\n\n"
        "/cancel to stop."
    )


def processing_text() -> str:
    return "Reading the document and drafting cards. This usually takes a few seconds."


def preview_text(
    title: str,
    source_name: str,
    cards: Sequence[GeneratedCard],
) -> str:
    qa_count = sum(1 for card in cards if card.kind == "qa")
    mcq_count = len(cards) - qa_count
    fallback = any(card.source == "fallback" for card in cards)
    lines = [
        "<b>Deck preview</b>",
        f"Title: <b>{safe(title, 120)}</b>",
        f"Source: {safe(source_name, 160)}",
        f"Cards: {len(cards)} ({qa_count} free-response, {mcq_count} multiple-choice)",
    ]
    if fallback:
        lines.append(
            "The model was unavailable, so the cards below were extracted directly from "
            "the document text."
        )
    sample = cards[0]
    lines.extend(
        [
            "",
            "<b>Sample card</b>",
            f"Q: {safe(sample.question, 360)}",
            f"A: {safe(sample.answer, ANSWER_PREVIEW_CHARS)}",
        ]
    )
    if sample.is_mcq and sample.options:
        options = "\n".join(
            f"{chr(65 + index)}. {safe(option, 90)}"
            for index, option in enumerate(sample.options)
        )
        lines.extend(["", options])
    lines.extend(["", "Save this deck or regenerate the card set."])
    return "\n".join(lines)


def deck_created_text(deck: Deck) -> str:
    return (
        f"Deck <b>{safe(deck.title, 120)}</b> saved with {deck.card_count} "
        f"card{'s' if deck.card_count != 1 else ''}.\n"
        "New cards are due now, so you can review them immediately."
    )


def decks_list_text(
    decks: Sequence[Deck], due: dict[str, int], page: int, pages: int
) -> str:
    if not decks:
        return NO_DECKS_TEXT
    lines = [f"<b>Your decks</b> - page {page + 1}/{pages}"]
    for deck in decks:
        due_count = due.get(deck.id, 0)
        lines.append(
            f"<b>{safe(deck.title, 80)}</b> - {deck.card_count} cards, {due_count} due"
        )
    return "\n".join(lines)


def deck_detail_text(deck: Deck, due_count: int, mastered: int) -> str:
    source = safe(deck.source_name, 160) if deck.source_name else "not recorded"
    return (
        f"<b>{safe(deck.title, 120)}</b>\n"
        f"Source: {source}\n"
        f"Cards: {deck.card_count} · mastered: {mastered}\n"
        f"Due now: {due_count}"
    )


def deck_cards_text(
    deck: Deck,
    cards: Sequence[Card],
    page: int,
    pages: int,
    offset: int,
) -> str:
    if not cards:
        return f"<b>{safe(deck.title, 120)}</b> has no cards."
    lines = [f"<b>{safe(deck.title, 120)}</b> - cards {page + 1}/{pages}"]
    for number, card in enumerate(cards, start=offset + 1):
        kind = "MCQ" if card.is_mcq else "Q&amp;A"
        lines.extend(
            [
                "",
                f"{number}. <b>{kind}</b>: {safe(card.question, 220)}",
                f"A: {safe(card.answer, 160)}",
            ]
        )
    return "\n".join(lines)


def question_text(card: Card, position: int, total: int, deck_title: str) -> str:
    header = (
        f"<b>Card {position} of {total}</b> · {safe(deck_title, 80)}"
        + (" · multiple choice" if card.is_mcq else "")
    )
    lines = [header, "", safe(card.question, 400)]
    if card.is_mcq:
        lines.append("")
        for index, option in enumerate(card.options):
            lines.append(f"{chr(65 + index)}. {safe(option, 120)}")
    return "\n".join(lines)


def answer_reveal_text(card: Card) -> str:
    lines = ["<b>Answer</b>", safe(card.answer, 1_200)]
    if card.explanation.strip():
        lines.extend(["", f"<i>{safe(card.explanation, 800)}</i>"])
    lines.extend(["", "Rate your recall with the buttons below."])
    return "\n".join(lines)


def mcq_feedback_text(card: Card, chosen_index: int, correct: bool) -> str:
    correct_index = card.correct_index if card.correct_index is not None else 0
    chosen = chr(65 + chosen_index)
    right = chr(65 + correct_index)
    headline = "Correct." if correct else f"Not quite. You chose {chosen}; the answer is {right}."
    lines = [
        f"<b>{headline}</b>",
        "",
        f"{right}. {safe(card.answer, 400)}",
    ]
    if card.explanation.strip():
        lines.extend(["", f"<i>{safe(card.explanation, 800)}</i>"])
    return "\n".join(lines)


def summary_text(
    session: QuizSession,
    deck_title: str,
    due_now: int,
    *,
    ended_early: bool,
) -> str:
    accuracy = round(session.accuracy * 100)
    lines = [
        f"<b>Session {'ended' if ended_early else 'complete'}</b> · "
        f"{safe(deck_title, 80)}",
        "",
        f"Reviewed: {session.answered} · correct: {session.correct} · "
        f"accuracy: {accuracy}%",
        f"Cards due now in this deck: {due_now}",
    ]
    if ended_early:
        lines.append(
            "The remaining cards stay in the deck; start a new review when you are ready."
        )
    else:
        lines.append("Every card was answered. Intervals were updated with SM-2.")
    return "\n".join(lines)


def due_overview_text(rows: Sequence[tuple[Deck, int]]) -> str:
    if not rows:
        return (
            "Nothing is due right now. New cards appear here when their interval "
            "elapses; /decks still lets you practise ahead of schedule."
        )
    total = sum(due_count for _deck, due_count in rows)
    lines = ["<b>Due now</b>"]
    for deck, due_count in rows[:DUE_OVERVIEW_LIMIT]:
        lines.append(f"<b>{safe(deck.title, 80)}</b> - {due_count} due")
    hidden = len(rows) - DUE_OVERVIEW_LIMIT
    if hidden > 0:
        lines.append(f"... and {hidden} more deck{'s' if hidden != 1 else ''}.")
    lines.extend(["", f"{total} cards ready across {len(rows)} deck(s)."])
    return "\n".join(lines)


def no_cards_due_text(deck: Deck) -> str:
    return (
        f"<b>{safe(deck.title, 120)}</b> has no cards due right now.\n"
        "You can practise the whole deck without changing the schedule."
    )


def deck_empty_text(deck: Deck) -> str:
    return f"<b>{safe(deck.title, 120)}</b> has no cards left. Delete it or create a new deck."


def no_mcq_text(deck: Deck) -> str:
    return (
        f"<b>{safe(deck.title, 120)}</b> has no multiple-choice cards. "
        "Practise it in Q&amp;A mode instead."
    )


def reminder_text(rows: Sequence[tuple[Deck, int]]) -> str:
    total = sum(due_count for _deck, due_count in rows)
    lines = [
        "<b>Daily review</b>",
        f"{total} card{'s' if total != 1 else ''} due today in "
        f"{len(rows)} deck{'s' if len(rows) != 1 else ''}:",
    ]
    for deck, due_count in rows[:REMINDER_DECK_LIMIT]:
        lines.append(f"· {safe(deck.title, 80)} - {due_count} due")
    hidden = len(rows) - REMINDER_DECK_LIMIT
    if hidden > 0:
        lines.append(f"· and {hidden} more deck{'s' if hidden != 1 else ''}")
    lines.append("")
    lines.append("A five minute review keeps the schedule honest.")
    return "\n".join(lines)


def confirm_card_delete_text(card: Card) -> str:
    return (
        "<b>Delete this card?</b>\n\n"
        f"{safe(card.question, 300)}\n\n"
        "This removes the card and its review history."
    )


def confirm_deck_delete_text(deck: Deck) -> str:
    return (
        "<b>Delete this deck?</b>\n\n"
        f"{safe(deck.title, 120)} has {deck.card_count} cards and all of their "
        "review history. This cannot be undone."
    )


def card_deleted_text(deck: Deck) -> str:
    return f"Card deleted. <b>{safe(deck.title, 120)}</b> now has {deck.card_count} cards."


def deck_deleted_text(title: str) -> str:
    return f"Deck <b>{safe(title, 120)}</b> deleted."


def delete_cancelled_text() -> str:
    return "Deletion cancelled."


def upload_failed_text(reason: str) -> str:
    return f"<b>Could not build the deck</b>\n\n{safe(reason, 500)}"


def stats_text(
    *,
    deck_count: int,
    card_count: int,
    due_count: int,
    reviews_30: int,
    retention_percent: int,
    mastered: int,
) -> str:
    return (
        "<b>Study statistics</b>\n\n"
        f"Decks: {deck_count} · cards: {card_count}\n"
        f"Due now: {due_count} · mastered (21+ day interval): {mastered}\n"
        f"Reviews in the last 30 days: {reviews_30}\n"
        f"30-day retention: {retention_percent}%"
    )


def stats_caption(retention_percent: int) -> str:
    return (
        f"Rolling 30-day accuracy and deck mastery. Current retention: "
        f"{retention_percent}%."
    )


def rating_toast(quality: int, interval_days: int) -> str:
    label = RATING_LABELS.get(quality, "Rated")
    return f"{label}. Next review {humanise_interval(interval_days)}."


def mcq_toast(correct: bool) -> str:
    return "Correct." if correct else "Not quite - check the explanation."
