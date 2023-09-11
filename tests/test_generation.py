"""LLM JSON validation, deduplication, fallback extraction and retries."""

from __future__ import annotations

import json

import httpx
import pytest

from nlp.card_generator import CardGenerator, DocumentText, document_from_text
from services.llm import LLMError
from tests.support import NOTES


def notes_document() -> DocumentText:
    return document_from_text(NOTES)


async def test_llm_cards_are_validated_deduped_and_truncated(make_llm) -> None:
    duplicate = {
        "kind": "qa",
        "question": "What does photosynthesis convert?",
        "answer": "Light energy into chemical energy",
        "explanation": "Chloroplasts capture photons.",
    }
    cards = [
        duplicate,
        dict(duplicate),
        {
            "kind": "qa",
            "question": "Which pigment absorbs red and blue wavelengths?",
            "answer": "Chlorophyll",
            "explanation": "It reflects green light.",
        },
        {
            "kind": "mcq",
            "question": "Where does the Calvin cycle take place?",
            "answer": "The chloroplast stroma",
            "explanation": "Carbon fixation happens in the stroma.",
            "options": ["Stroma", "Cytosol", "Nucleus", "Mitochondria"],
            "correct_index": 0,
        },
        {
            "kind": "qa",
            "question": "Which gas is released during photosynthesis?",
            "answer": "Oxygen",
            "explanation": "Water splitting releases oxygen.",
        },
    ]
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"cards": cards})}}]},
        )

    generator = CardGenerator(make_llm(handler), max_cards=3)
    generated = await generator.generate(notes_document())
    assert len(generated) == 3
    assert len({card.question for card in generated}) == 3
    assert all(card.source == "llm" for card in generated)
    assert generated[2].kind == "mcq"
    assert generated[2].options == ["Stroma", "Cytosol", "Nucleus", "Mitochondria"]
    assert all("released during photosynthesis" not in card.question for card in generated)
    body = json.loads(requests[0].content)
    assert body["response_format"] == {"type": "json_object"}
    assert body["model"] == "study-model"


async def test_malformed_json_falls_back_to_extractive(make_llm) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"choices": [{"message": {"content": "definitely not json"}}]}
        )

    generator = CardGenerator(make_llm(handler), max_cards=3)
    generated = await generator.generate(notes_document())
    assert generated
    assert all(card.source == "fallback" for card in generated)
    assert all(card.kind == "qa" for card in generated)
    assert all("_____" in card.question for card in generated)
    assert all(card.answer for card in generated)
    assert len(generated) <= 3


async def test_invalid_mcq_cards_are_dropped(make_llm) -> None:
    cards = [
        {
            "kind": "mcq",
            "question": "Which option is incomplete?",
            "answer": "A",
            "explanation": "Only three options were supplied.",
            "options": ["A", "B", "C"],
            "correct_index": 0,
        },
        {
            "kind": "mcq",
            "question": "Which option has an out-of-range answer?",
            "answer": "A",
            "explanation": "The index is invalid.",
            "options": ["A", "B", "C", "D"],
            "correct_index": 9,
        },
        {"kind": "qa", "question": "Short?", "answer": "Nope"},
        {
            "kind": "qa",
            "question": "Which gas do plants absorb during photosynthesis?",
            "answer": "Carbon dioxide",
            "explanation": "It is fixed by the Calvin cycle.",
        },
    ]
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"cards": cards})}}]},
        )

    generator = CardGenerator(make_llm(handler), max_cards=5)
    generated = await generator.generate(notes_document())
    assert len(generated) == 1
    assert generated[0].question.endswith("during photosynthesis?")
    assert len(seen) == 1


async def test_long_document_reaches_late_chunks(make_llm) -> None:
    filler = "Photosynthesis converts light energy into chemical energy. " * 735
    marker = "The late marker ZEBRA appears only in the final chunk."
    document = document_from_text(filler + marker)
    assert len(document.text) > 40_000
    assert len(document.chunks) >= 4

    prompts: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        prompts.append(body["messages"][1]["content"])
        index = len(prompts)
        cards = [
            {
                "kind": "qa",
                "question": f"Which concept is covered in chunk {index} of the notes?",
                "answer": "A concept",
                "explanation": "Recorded by the chunked generator.",
            }
        ]
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": json.dumps({"cards": cards})}}]},
        )

    generator = CardGenerator(make_llm(handler), max_cards=5)
    generated = await generator.generate(document)
    assert len(prompts) == len(document.chunks[:5])
    assert 1 < len(prompts) <= 5
    assert marker in prompts[-1]
    assert len(generated) == len(prompts)
    assert all(card.source == "llm" for card in generated)


async def test_client_retries_with_backoff_and_strips_code_fences(make_llm) -> None:
    attempts: list[int] = []
    delays: list[float] = []

    async def record_sleep(delay: float) -> None:
        delays.append(delay)

    payload = {
        "cards": [{"kind": "qa", "question": "Is retry covered?", "answer": "Yes"}]
    }

    def handler(_request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if len(attempts) < 3:
            return httpx.Response(503, json={"error": "busy"})
        fenced = "\u0060\u0060\u0060json\n" + json.dumps(payload) + "\n\u0060\u0060\u0060"
        return httpx.Response(200, json={"choices": [{"message": {"content": fenced}}]})

    client = make_llm(handler, max_retries=3, sleep=record_sleep)
    decoded = await client.chat_json("system", "user")
    assert decoded["cards"][0]["answer"] == "Yes"
    assert len(attempts) == 3
    assert len(delays) == 2
    assert 0.5 <= delays[0] <= 0.8
    assert 1.0 <= delays[1] <= 1.3

    failing: list[int] = []

    def always_failing(_request: httpx.Request) -> httpx.Response:
        failing.append(1)
        return httpx.Response(500, json={"error": "down"})

    failing_client = make_llm(always_failing, max_retries=2)
    with pytest.raises(LLMError) as excinfo:
        await failing_client.chat_json("system", "user")
    assert excinfo.value.attempts == 2
    assert len(failing) == 2

    def text_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Plain text answer"}}]},
        )

    text_client = make_llm(text_handler)
    assert await text_client.chat_text("system", "user") == "Plain text answer"
