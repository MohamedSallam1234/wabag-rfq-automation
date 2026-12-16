"""Born-digital PDF → Markdown extraction (text + tables) via pymupdf4llm.

Employer technical specifications can run to hundreds or thousands of pages and are bloated
by images, embedded fonts, and color. For RFQ automation the model only needs the text and
tables, so at upload time we convert born-digital PDFs to a compact Markdown artifact and
store only that. Scanned / image-only PDFs have no extractable text and are rejected upstream
(no OCR).

``pymupdf4llm`` (and its PyMuPDF backend) are AGPL-3.0 — acceptable for this internal-only tool.
"""

import logging

import pymupdf
import pymupdf4llm

logger = logging.getLogger(__name__)

#: Minimum alphanumeric characters a PDF must yield from a plain text-layer scan to be treated
#: as born-digital. Below this we reject it as image-only (scanned, "Print to PDF", or
#: text-as-outlines) — there is no extractable text to slim, and no OCR.
_MIN_TEXT_CHARS = 16


class NoExtractableTextError(Exception):
    """Raised when a PDF yields no extractable text (image-only / scanned; no OCR)."""


def _has_text_layer(doc: pymupdf.Document) -> bool:
    """Cheaply report whether the PDF has an extractable text layer.

    Uses PyMuPDF's plain ``get_text`` (no table detection), accumulating alphanumeric characters
    and stopping as soon as the threshold is reached. This is the **fast pre-check**: a
    born-digital doc trips the threshold on its first page or two, while an image-only doc is
    scanned in full (seconds) and rejected — *before* the expensive ``pymupdf4llm`` table
    detector, which would otherwise grind for many minutes over a graphics-heavy, textless PDF.
    """
    alnum = 0
    for i in range(doc.page_count):
        page = doc.load_page(i)
        alnum += sum(ch.isalnum() for ch in page.get_text("text"))
        if alnum >= _MIN_TEXT_CHARS:
            return True
    return False


def _alnum(text: str) -> int:
    """Count alphanumeric characters (the yardstick for "how much text survived")."""
    return sum(ch.isalnum() for ch in text)


def _recover_page(doc: pymupdf.Document, index: int, converted: str) -> tuple[str, bool]:
    """Return a page's Markdown, recovering text that ``pymupdf4llm`` dropped.

    Some PDFs (e.g. vendor quotations exported from ERP systems) draw the page background as
    vector graphics. ``pymupdf4llm`` then treats the text as part of the graphic and returns an
    empty page although the text layer is intact. When the conversion keeps less than half of the
    page's raw text layer, re-convert that one page with ``ignore_graphics=True`` (the default
    conversion stays first because line-based table detection needs the graphics) and, failing
    that, fall back to the plain text layer. Returns ``(markdown, recovered)``.
    """
    raw = doc.load_page(index).get_text("text")
    raw_count = _alnum(raw)
    if raw_count < _MIN_TEXT_CHARS or _alnum(converted) * 2 >= raw_count:
        return converted, False
    retry = pymupdf4llm.to_markdown(
        doc, pages=[index], page_chunks=True, ignore_graphics=True, show_progress=False
    )
    retry_text = str(retry[0].get("text", "")).strip() if retry else ""
    if _alnum(retry_text) * 2 >= raw_count:
        return retry_text, True
    return raw.strip(), True


def extract_pdf_pages(path: str) -> tuple[list[str], int]:
    """Convert a born-digital PDF to Markdown **per page**; return ``(pages, page_count)``.

    ``pages[i]`` is the Markdown of page ``i + 1``. Pages whose text ``pymupdf4llm`` dropped are
    recovered (see :func:`_recover_page`).

    Raises:
        NoExtractableTextError: The PDF has no extractable text layer (image-only / scanned).
        Exception: If the file is not a readable PDF (propagated from PyMuPDF); this includes
            encrypted / password-protected files.
    """
    doc = pymupdf.open(path)
    try:
        page_count: int = doc.page_count
        if not _has_text_layer(doc):
            raise NoExtractableTextError("no extractable text layer")
        chunks = pymupdf4llm.to_markdown(doc, page_chunks=True, show_progress=False)
        pages: list[str] = []
        recovered = 0
        for index, chunk in enumerate(chunks):
            text, was_recovered = _recover_page(doc, index, str(chunk.get("text", "")).strip())
            recovered += was_recovered
            pages.append(text)
    finally:
        doc.close()
    if recovered:
        logger.info("recovered %d of %d PDF page(s) dropped by pymupdf4llm", recovered, page_count)
    return pages, page_count


def extract_pdf_markdown(path: str) -> tuple[str, int]:
    """Convert a born-digital PDF to Markdown (text + tables); return ``(markdown, page_count)``.

    Args:
        path: Filesystem path to the PDF.

    Returns:
        The extracted GitHub-flavored Markdown (tables preserved; pages joined by a blank line)
        and the PDF's page count.

    Raises:
        NoExtractableTextError: The PDF has no extractable text layer (image-only / scanned).
        Exception: If the file is not a readable PDF (propagated from PyMuPDF); this includes
            encrypted / password-protected files.
    """
    pages, page_count = extract_pdf_pages(path)
    return "\n\n".join(page for page in pages if page), page_count
