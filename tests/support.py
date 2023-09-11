"""Small builders shared by several test modules."""

from __future__ import annotations

from aiogram.types import InlineKeyboardMarkup

from db.models import CardSeed


def button_data(markup: InlineKeyboardMarkup | None, label: str) -> str:
    assert markup is not None, "expected an inline keyboard"
    for row in markup.inline_keyboard:
        for button in row:
            if button.text == label or label in (button.text or ""):
                assert button.callback_data is not None
                return button.callback_data
    labels = [button.text for row in markup.inline_keyboard for button in row]
    raise AssertionError(f"button {label!r} not found in {labels}")


def keyboard_labels(markup: InlineKeyboardMarkup | None) -> list[str]:
    assert markup is not None, "expected an inline keyboard"
    return [button.text or "" for row in markup.inline_keyboard for button in row]


def callback_labels(markup: InlineKeyboardMarkup | None) -> list[str]:
    assert markup is not None, "expected an inline keyboard"
    return [
        button.callback_data or "" for row in markup.inline_keyboard for button in row
    ]


def qa_seed(
    question: str = "Which organelle produces ATP in eukaryotic cells?",
    *,
    answer: str = "The mitochondrion",
    explanation: str = "Oxidative phosphorylation happens on the inner membrane.",
) -> CardSeed:
    return CardSeed(
        question=question,
        answer=answer,
        explanation=explanation,
        kind="qa",
    )


def mcq_seed(
    question: str = "Which molecule carries the genetic code in cells?",
    *,
    answer: str = "DNA",
    options: tuple[str, str, str, str] = ("Protein", "DNA", "Lipid", "Glucose"),
    correct_index: int = 1,
    explanation: str = "DNA stores inherited information.",
) -> CardSeed:
    return CardSeed(
        question=question,
        answer=answer,
        explanation=explanation,
        kind="mcq",
        options=options,
        correct_index=correct_index,
    )


NOTES = (
    "Photosynthesis converts light energy into chemical energy inside chloroplasts. "
    "Chlorophyll absorbs red and blue wavelengths while reflecting green light. "
    "The Calvin cycle fixes carbon dioxide into glucose using ATP and NADPH. "
    "Cellular respiration releases energy by oxidising glucose in the mitochondria."
)
