"""PDF, Markdown and plain-text extraction plus chunking bounds."""

from __future__ import annotations

import pytest

from nlp.card_generator import (
    DocumentError,
    chunk_text,
    document_from_text,
    extract_text,
)


def build_pdf(text: str, *, pages: int = 1) -> bytes:
    import pymupdf

    document = pymupdf.open()
    for _ in range(pages):
        page = document.new_page()
        page.insert_text((72, 72), text)
    payload = document.tobytes()
    document.close()
    return payload


def test_extract_pdf_text_and_page_count() -> None:
    payload = build_pdf("Photosynthesis converts light energy into chemical energy.", pages=2)
    document = extract_text("lecture.pdf", payload)
    assert document.source_type == "pdf"
    assert document.page_count == 2
    assert document.is_pdf is True
    assert "Photosynthesis" in document.text
    assert document.char_count == len(document.text)
    assert document.chunks
    assert all(len(chunk) <= 12_000 for chunk in document.chunks)


def test_extract_markdown_and_chunk_overlap() -> None:
    body = " ".join(
        f"Paragraph {index} explains how enzyme kinetics depend on temperature and pH."
        for index in range(420)
    )
    markdown = f"# Enzymology notes\n\n{body}"
    document = extract_text("enzymology.md", markdown.encode("utf-8"))
    assert document.source_type == "text"
    assert document.page_count == 1
    assert document.text.startswith("# Enzymology notes")
    assert len(document.chunks) > 1
    assert all(len(chunk) <= 12_000 for chunk in document.chunks)
    assert document.chunks[0][-500:] == document.chunks[1][:500]
    assert chunk_text("short text") == ["short text"]


def test_rejects_oversize_unsupported_empty_and_short_inputs() -> None:
    with pytest.raises(DocumentError, match="larger"):
        extract_text("notes.txt", b"x" * 4_096, max_bytes=1_024)
    with pytest.raises(DocumentError, match="Unsupported file type"):
        extract_text("slides.pptx", b"not a real deck")
    with pytest.raises(DocumentError, match="empty"):
        extract_text("notes.txt", b"")
    with pytest.raises(DocumentError, match="enough text"):
        extract_text("notes.txt", b"Only a few words.")
    with pytest.raises(DocumentError):
        document_from_text("too short")
    with pytest.raises(ValueError):
        chunk_text("content", size=10, overlap=10)
