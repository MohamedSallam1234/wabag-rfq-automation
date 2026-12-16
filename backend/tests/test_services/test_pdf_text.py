"""Tests for born-digital PDF → Markdown extraction (text + tables, no-text guard)."""

import io
import os
import tempfile
from collections.abc import Iterator

import pytest
from pypdf import PdfWriter
from reportlab.lib import colors
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import PageBreak, Paragraph, SimpleDocTemplate, Table, TableStyle

from app.services.ingestion import pdf_text
from app.services.ingestion.pdf_text import (
    NoExtractableTextError,
    extract_pdf_markdown,
    extract_pdf_pages,
)


# --------------------------------------------------------------------------- #
# PDF-fixture builders
# --------------------------------------------------------------------------- #
def _text_table_pdf_bytes(pages: int = 1) -> bytes:
    """A born-digital PDF with a paragraph and a bordered table on each page."""
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize=letter)
    styles = getSampleStyleSheet()
    story: list[object] = []
    for i in range(pages):
        story.append(Paragraph("Equipment specification for centrifugal pumps.", styles["Normal"]))
        rows = [
            ["Tag", "Description", "Qty"],
            ["P-101", "Centrifugal pump", "2"],
            ["V-201", "Pressure vessel", "1"],
        ]
        table = Table(rows)
        table.setStyle(TableStyle([("GRID", (0, 0), (-1, -1), 1, colors.black)]))
        story.append(table)
        if i < pages - 1:
            story.append(PageBreak())
    doc.build(story)
    return buffer.getvalue()


def _blank_pdf_bytes(pages: int = 1) -> bytes:
    """An image-free, textless PDF — stands in for a scanned / image-only document."""
    writer = PdfWriter()
    for _ in range(pages):
        writer.add_blank_page(width=72, height=72)
    buffer = io.BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


def _write_temp_pdf(data: bytes) -> Iterator[str]:
    fd, path = tempfile.mkstemp(suffix=".pdf")
    os.close(fd)
    with open(path, "wb") as handle:
        handle.write(data)
    try:
        yield path
    finally:
        os.unlink(path)


@pytest.fixture
def text_table_pdf() -> Iterator[str]:
    yield from _write_temp_pdf(_text_table_pdf_bytes(pages=1))


@pytest.fixture
def two_page_pdf() -> Iterator[str]:
    yield from _write_temp_pdf(_text_table_pdf_bytes(pages=2))


@pytest.fixture
def blank_pdf() -> Iterator[str]:
    yield from _write_temp_pdf(_blank_pdf_bytes(pages=1))


@pytest.fixture
def blank_pdf_multipage() -> Iterator[str]:
    yield from _write_temp_pdf(_blank_pdf_bytes(pages=5))


# --------------------------------------------------------------------------- #
# extract_pdf_markdown
# --------------------------------------------------------------------------- #
def test_extracts_text_and_table_as_markdown(text_table_pdf: str) -> None:
    markdown, page_count = extract_pdf_markdown(text_table_pdf)

    assert page_count == 1
    # Paragraph text survives.
    assert "centrifugal pumps" in markdown.lower()
    # Table is preserved as a GitHub-flavored Markdown table (header separator + cell values).
    assert "---" in markdown
    assert markdown.count("|") >= 6
    assert "P-101" in markdown
    assert "Pressure vessel" in markdown


def test_reports_page_count(two_page_pdf: str) -> None:
    _, page_count = extract_pdf_markdown(two_page_pdf)
    assert page_count == 2


def test_textless_pdf_raises_no_extractable_text(blank_pdf: str) -> None:
    with pytest.raises(NoExtractableTextError):
        extract_pdf_markdown(blank_pdf)


def test_textless_multipage_pdf_raises_no_extractable_text(blank_pdf_multipage: str) -> None:
    # The fast pre-check must scan every page before concluding there is no text layer (and
    # bail out before the expensive table detector runs).
    with pytest.raises(NoExtractableTextError):
        extract_pdf_markdown(blank_pdf_multipage)


# --------------------------------------------------------------------------- #
# extract_pdf_pages (+ recovery of pages pymupdf4llm drops)
# --------------------------------------------------------------------------- #
def test_extract_pdf_pages_splits_per_page(two_page_pdf: str) -> None:
    pages, page_count = extract_pdf_pages(two_page_pdf)
    assert page_count == 2
    assert len(pages) == 2
    assert all("P-101" in page for page in pages)


def test_dropped_page_is_recovered(two_page_pdf: str, monkeypatch: pytest.MonkeyPatch) -> None:
    real = pdf_text.pymupdf4llm.to_markdown

    def dropping(doc: object, **kwargs: object) -> list[dict[str, object]]:
        chunks = real(doc, **kwargs)
        if not kwargs.get("ignore_graphics"):
            chunks[1]["text"] = ""  # simulate the vector-background page coming back empty
        return chunks  # type: ignore[no-any-return]

    monkeypatch.setattr(pdf_text.pymupdf4llm, "to_markdown", dropping)
    pages, _ = extract_pdf_pages(two_page_pdf)
    assert "P-101" in pages[1]
    markdown, _ = extract_pdf_markdown(two_page_pdf)
    assert markdown.count("P-101") == 2


def test_falls_back_to_text_layer_when_retry_also_fails(
    two_page_pdf: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = pdf_text.pymupdf4llm.to_markdown

    def always_dropping(doc: object, **kwargs: object) -> list[dict[str, object]]:
        chunks = real(doc, **kwargs)
        chunks[-1]["text"] = ""
        return chunks  # type: ignore[no-any-return]

    monkeypatch.setattr(pdf_text.pymupdf4llm, "to_markdown", always_dropping)
    pages, _ = extract_pdf_pages(two_page_pdf)
    assert "P-101" in pages[1]  # plain get_text("text") fallback


def test_intact_pages_are_not_reconverted(
    two_page_pdf: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = pdf_text.pymupdf4llm.to_markdown
    calls: list[dict[str, object]] = []

    def counting(doc: object, **kwargs: object) -> object:
        calls.append(kwargs)
        return real(doc, **kwargs)

    monkeypatch.setattr(pdf_text.pymupdf4llm, "to_markdown", counting)
    extract_pdf_pages(two_page_pdf)
    assert len(calls) == 1
