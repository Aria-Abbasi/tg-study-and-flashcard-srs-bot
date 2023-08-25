"""Document extraction and flashcard generation.

PDF text is read with PyMuPDF; Markdown and plain text are decoded directly.
Generation asks an OpenAI-compatible chat completion endpoint for a JSON batch,
validates every card with pydantic, deduplicates questions, and falls back to a
deterministic cloze extractor when the model is unavailable or malformed.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import pymupdf
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from services.llm import AsyncLLMClient, LLMError

logger = logging.getLogger(__name__)

MAX_UPLOAD_BYTES = 2_097_152
MAX_CHUNK_CHARS = 12_000
CHUNK_OVERLAP_CHARS = 500
MIN_DOCUMENT_CHARS = 40
MAX_GENERATION_CHUNKS = 5
MIN_QUESTION_CHARS = 8
MAX_QUESTION_CHARS = 400

SUPPORTED_SUFFIXES = frozenset({".pdf", ".txt", ".md", ".markdown"})

SYSTEM_PROMPT = (
    "You turn study material into high quality flashcards. "
    "Return a single JSON object and nothing else. "
    "Each card must have: kind (qa or mcq), question, answer, explanation, "
    "options and correct_index. Free-response cards use kind=qa with options=null "
    "and correct_index=null. Multiple-choice cards use kind=mcq with exactly four "
    "distinct options, correct_index between 0 and 3, and a non-empty explanation. "
    "Questions must be self-contained, specific, 8 to 400 characters long, and test "
    "one fact from the document. Never invent facts that are absent from the source."
)

SCHEMA_HINT = (
    '{"cards": [{"kind": "qa", "question": "string", "answer": "string", '
    '"explanation": "string", "options": null, "correct_index": null}, '
    '{"kind": "mcq", "question": "string", "answer": "string", '
    '"explanation": "string", "options": ["a", "b", "c", "d"], "correct_index": 0}]}'
)

STOPWORDS = frozenset(
    {
        "about",
        "after",
        "again",
        "against",
        "also",
        "among",
        "another",
        "because",
        "before",
        "between",
        "could",
        "during",
        "every",
        "first",
        "found",
        "from",
        "further",
        "have",
        "having",
        "into",
        "itself",
        "many",
        "might",
        "more",
        "most",
        "must",
        "other",
        "over",
        "same",
        "shall",
        "should",
        "some",
        "such",
        "than",
        "that",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "under",
        "until",
        "very",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "with",
        "within",
        "would",
        "your",
    }
)

SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+|\n+")
WORD_PATTERN = re.compile(r"[A-Za-z][A-Za-z'-]{4,}")
NON_WORD = re.compile(r"[^\w\s]+", re.UNICODE)


class DocumentError(ValueError):
    """Raised when an upload cannot be turned into readable text."""


class CardGenerationError(RuntimeError):
    """Raised when neither the model nor the extractive fallback produced cards."""


@dataclass(frozen=True, slots=True)
class DocumentText:
    filename: str
    text: str
    page_count: int
    source_type: str
    chunks: tuple[str, ...]

    @property
    def char_count(self) -> int:
        return len(self.text)

    @property
    def is_pdf(self) -> bool:
        return self.source_type == "pdf"


class GeneratedCard(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)

    kind: Literal["qa", "mcq"]
    question: str = Field(min_length=MIN_QUESTION_CHARS, max_length=MAX_QUESTION_CHARS)
    answer: str = Field(min_length=1, max_length=2_000)
    explanation: str = Field(default="", max_length=2_000)
    options: list[str] | None = None
    correct_index: int | None = None
    source: Literal["llm", "fallback"] = "llm"

    @model_validator(mode="after")
    def _validate_shape(self) -> GeneratedCard:
        if self.kind == "mcq":
            if self.options is None or len(self.options) != 4:
                raise ValueError("multiple-choice cards need exactly four options")
            cleaned = [option.strip() for option in self.options]
            if any(not option for option in cleaned):
                raise ValueError("multiple-choice options must not be blank")
            if len({option.casefold() for option in cleaned}) != 4:
                raise ValueError("multiple-choice options must be distinct")
            if self.correct_index is None or not 0 <= self.correct_index <= 3:
                raise ValueError("correct_index must be between 0 and 3")
            if not self.explanation.strip():
                raise ValueError("multiple-choice cards need an explanation")
            self.options = cleaned
        else:
            if self.options:
                raise ValueError("free-response cards cannot carry options")
            if self.correct_index is not None:
                raise ValueError("free-response cards cannot carry correct_index")
            self.options = None
        return self

    @property
    def is_mcq(self) -> bool:
        return self.kind == "mcq"


class CardEnvelope(BaseModel):
    """Strict shape of the model response envelope."""

    model_config = ConfigDict(extra="ignore")

    cards: list[dict[str, Any]]


def normalise_question(question: str) -> str:
    collapsed = " ".join(question.casefold().split())
    return NON_WORD.sub("", collapsed).strip()


def chunk_text(
    text: str,
    *,
    size: int = MAX_CHUNK_CHARS,
    overlap: int = CHUNK_OVERLAP_CHARS,
) -> list[str]:
    """Split text into fixed windows that share an overlap of at most size-1 chars."""

    if size <= 0:
        raise ValueError("chunk size must be positive")
    if overlap < 0 or overlap >= size:
        raise ValueError("chunk overlap must be non-negative and smaller than the size")
    clean = text.strip()
    if not clean:
        return []
    chunks: list[str] = []
    start = 0
    length = len(clean)
    while start < length:
        end = min(length, start + size)
        chunks.append(clean[start:end])
        if end >= length:
            break
        start = end - overlap
    return chunks


def normalise_text(text: str) -> str:
    cleaned = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    lines = [line.rstrip() for line in cleaned.split("\n")]
    collapsed = "\n".join(lines)
    collapsed = re.sub(r"\n{3,}", "\n\n", collapsed)
    return collapsed.strip()


def _decode_text(payload: bytes) -> str:
    try:
        return payload.decode("utf-8")
    except UnicodeDecodeError:
        return payload.decode("utf-8", errors="replace")


def _extract_pdf(payload: bytes) -> tuple[str, int]:
    try:
        document = pymupdf.open(stream=payload, filetype="pdf")
    except Exception as exc:
        raise DocumentError("That PDF could not be opened; try exporting it again") from exc
    try:
        page_count = int(document.page_count)
        if page_count == 0:
            raise DocumentError("The PDF has no pages")
        try:
            pages = [page.get_text("text") for page in document]
        except Exception as exc:
            raise DocumentError(
                "That PDF could not be read; export it as a text-based PDF and retry"
            ) from exc
    finally:
        document.close()
    return "\n\n".join(pages), page_count


def extract_text(
    filename: str,
    payload: bytes,
    *,
    max_bytes: int = MAX_UPLOAD_BYTES,
) -> DocumentText:
    """Turn an uploaded file into normalised text and overlapping chunks."""

    if not filename or not filename.strip():
        raise DocumentError("The upload is missing a filename")
    name = Path(filename).name
    suffix = Path(name).suffix.lower()
    if suffix not in SUPPORTED_SUFFIXES:
        supported = ", ".join(sorted(SUPPORTED_SUFFIXES))
        raise DocumentError(f"Unsupported file type {suffix or '(none)'}. Send one of: {supported}")
    if not payload:
        raise DocumentError("The uploaded file is empty")
    if len(payload) > max_bytes:
        raise DocumentError(f"The file is larger than the {max_bytes} byte upload limit")

    if suffix == ".pdf":
        raw_text, page_count = _extract_pdf(payload)
        source_type = "pdf"
    else:
        raw_text = _decode_text(payload)
        page_count = 1
        source_type = "text"

    text = normalise_text(raw_text)
    if len(text) < MIN_DOCUMENT_CHARS:
        raise DocumentError(
            "I could not read enough text from this file. Scanned PDFs need an OCR pass first."
        )
    chunks = tuple(chunk_text(text))
    return DocumentText(
        filename=name,
        text=text,
        page_count=page_count,
        source_type=source_type,
        chunks=chunks,
    )


def document_from_text(text: str, *, filename: str = "Pasted notes") -> DocumentText:
    cleaned = normalise_text(text)
    if len(cleaned) < MIN_DOCUMENT_CHARS:
        raise DocumentError("That note is too short; paste at least a full paragraph")
    return DocumentText(
        filename=filename,
        text=cleaned,
        page_count=1,
        source_type="text",
        chunks=tuple(chunk_text(cleaned)),
    )


class CardGenerator:
    """Produce validated flashcards from extracted document text."""

    def __init__(self, llm: AsyncLLMClient | None, *, max_cards: int = 20) -> None:
        if max_cards < 1:
            raise ValueError("max_cards must be positive")
        self._llm = llm
        self._max_cards = max_cards

    async def generate(
        self, document: DocumentText, max_cards: int | None = None
    ) -> list[GeneratedCard]:
        limit = self._resolve_limit(max_cards)
        cards: list[GeneratedCard] = []
        if self._llm is not None:
            chunks = document.chunks[:MAX_GENERATION_CHUNKS]
            if not chunks:
                chunks = (document.text,)
            per_chunk = max(1, limit // len(chunks))
            selected: list[GeneratedCard] = []
            seen: set[str] = set()
            for index, chunk in enumerate(chunks, start=1):
                try:
                    payload = await self._llm.chat_json(
                        SYSTEM_PROMPT,
                        self._build_prompt(
                            document, per_chunk, chunk, index, len(chunks)
                        ),
                        schema_hint=SCHEMA_HINT,
                        validator=CardEnvelope,
                    )
                except LLMError as exc:
                    logger.warning(
                        "card_generation_failed",
                        extra={
                            "status_code": exc.status_code,
                            "attempts": exc.attempts,
                            "chunk_index": index,
                            "mode": "fallback",
                        },
                    )
                    break
                entries = payload.get("cards")
                if isinstance(entries, list):
                    for card in self._select_cards(entries, per_chunk):
                        key = normalise_question(card.question)
                        if not key or key in seen:
                            continue
                        seen.add(key)
                        selected.append(card)
                        if len(selected) >= limit:
                            break
                if len(selected) >= limit:
                    break
            cards = selected
            if cards:
                return cards
        fallback = self._fallback_cards(document.text, limit)
        if fallback:
            logger.info("card_generation_fallback", extra={"cards": len(fallback)})
            return fallback
        raise CardGenerationError(
            "I could not derive any flashcards from this document. Add more explanatory text."
        )

    def _resolve_limit(self, max_cards: int | None) -> int:
        if max_cards is None:
            return self._max_cards
        return max(1, min(int(max_cards), self._max_cards))

    def _build_prompt(
        self,
        document: DocumentText,
        limit: int,
        chunk: str,
        index: int,
        total: int,
    ) -> str:
        pages = f"{document.page_count} page(s)"
        return (
            f"Document: {document.filename} ({pages}), part {index} of {total}.\n"
            f"Write at most {limit} flashcards from this part. "
            "Use a mix of qa and mcq cards.\n"
            "Cover the most important concepts in this part first.\n\n---\n"
            f"{chunk}"
        )

    def _select_cards(self, raw_cards: Any, limit: int) -> list[GeneratedCard]:
        if not isinstance(raw_cards, list):
            return []
        selected: list[GeneratedCard] = []
        seen: set[str] = set()
        for entry in raw_cards:
            if len(selected) >= limit:
                break
            if not isinstance(entry, dict):
                continue
            candidate = dict(entry)
            candidate.setdefault("source", "llm")
            if candidate.get("options") in ([], {}, ""):
                candidate["options"] = None
            try:
                card = GeneratedCard.model_validate(candidate)
            except ValidationError as exc:
                logger.debug("card_rejected", extra={"errors": len(exc.errors())})
                continue
            key = normalise_question(card.question)
            if not key or key in seen:
                continue
            seen.add(key)
            selected.append(card)
        return selected

    def _fallback_cards(self, text: str, limit: int) -> list[GeneratedCard]:
        cards: list[GeneratedCard] = []
        seen: set[str] = set()
        for sentence in SENTENCE_SPLIT.split(text):
            if len(cards) >= limit:
                break
            collapsed = " ".join(sentence.split())
            if not 40 <= len(collapsed) <= 320:
                continue
            if "_____" in collapsed:
                continue
            term = self._pick_term(collapsed)
            if term is None:
                continue
            cloze = re.sub(
                rf"\b{re.escape(term)}\b",
                "_____",
                collapsed,
                count=1,
                flags=re.IGNORECASE,
            )
            if "_____" not in cloze:
                continue
            question = f"Fill in the blank: {cloze}"
            if len(question) > MAX_QUESTION_CHARS:
                question = f"{question[: MAX_QUESTION_CHARS - 3].rstrip()}..."
            if len(question) < MIN_QUESTION_CHARS or "_____" not in question:
                continue
            key = normalise_question(question)
            if key in seen:
                continue
            try:
                card = GeneratedCard(
                    kind="qa",
                    question=question,
                    answer=term,
                    explanation="Extracted from the uploaded document.",
                    source="fallback",
                )
            except ValidationError:
                continue
            seen.add(key)
            cards.append(card)
        return cards

    @staticmethod
    def _pick_term(sentence: str) -> str | None:
        candidates = [
            word for word in WORD_PATTERN.findall(sentence) if word.casefold() not in STOPWORDS
        ]
        if not candidates:
            return None
        candidates.sort(key=len, reverse=True)
        return candidates[0]
