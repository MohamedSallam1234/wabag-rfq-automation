"""Convert the RFQ Package and vendor offers to page-marked Markdown and build the TCM message.

The TCM prompt (its section I) expects ``<rfq>`` and ``<vendor name="…">`` blocks whose documents
are split by markers — ``<<<DOC id="<file>" PAGE="<n>">>>`` — so the model can cite vendor
evidence by file name and PDF page. PDFs are converted page by page
(:func:`~app.services.ingestion.pdf_text.extract_pdf_pages`); other formats have no pages and get a
single page-less ``<<<DOC id="<file>">>>`` marker (the prompt then cites a section or table name).

Offers are converted **on the fly**: each upload is spooled to a temp file (size-capped and
magic-checked by :func:`~app.services.ingestion.validation.spool_upload`), converted, and the temp
file deleted. Nothing about an offer is stored or classified.
"""

import contextlib
import os
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass

import anyio
from fastapi import UploadFile

from app.core.config import Settings
from app.services.ingestion.excel_parser import extract_xls_markdown, extract_xlsx_markdown
from app.services.ingestion.filetype import normalize_extension
from app.services.ingestion.pdf_text import NoExtractableTextError, extract_pdf_pages
from app.services.ingestion.validation import UploadValidationError, spool_upload
from app.services.ingestion.word_parser import extract_docx_markdown

#: Offer types with no magic-byte signature; validated by a strict UTF-8 decode instead.
TEXT_EXTENSIONS = frozenset({".md", ".txt"})

_SPREADSHEET_EXTENSIONS = frozenset({".xlsx", ".xls"})
_HTTP_UNSUPPORTED = 415
_HTTP_UNPROCESSABLE = 422


class RfqConversionError(Exception):
    """The stored RFQ Package could not be converted to Markdown."""


@dataclass(frozen=True)
class SourceFile:
    """One converted file: its name, marked Markdown, and page count (0 when page-less)."""

    name: str
    markdown: str
    pages: int = 0


@dataclass(frozen=True)
class VendorPackage:
    """All converted offer files of one vendor; ``name`` becomes ``<vendor name="…">``."""

    name: str
    files: list[SourceFile]


def mark_pages(name: str, pages: Sequence[str]) -> str:
    """Join per-page Markdown, preceding page ``n`` with ``<<<DOC id="name" PAGE="n">>>``."""
    return "\n\n".join(
        f'<<<DOC id="{name}" PAGE="{number}">>>\n{text.strip()}'
        for number, text in enumerate(pages, start=1)
    )


def mark_document(name: str, markdown: str) -> str:
    """Precede a page-less document with a single ``<<<DOC id="name">>>`` marker."""
    return f'<<<DOC id="{name}">>>\n{markdown.strip()}'


def _decode_text(path: str, filename: str) -> str:
    """Strictly decode a plain-text offer (UTF-8, optional BOM); reject binary content."""
    with open(path, "rb") as handle:
        data = handle.read()
    if b"\x00" in data:
        raise UploadValidationError(_HTTP_UNPROCESSABLE, f"{filename}: is not a text file")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise UploadValidationError(
            _HTTP_UNPROCESSABLE, f"{filename}: is not valid UTF-8 text"
        ) from exc


def _has_table(markdown: str) -> bool:
    """Spreadsheet Markdown always carries ``## sheet`` headings; data means at least one table."""
    return "|" in markdown


def _xlsx_text(path: str) -> str:
    return extract_xlsx_markdown(path)[0]


def _xls_text(path: str) -> str:
    return extract_xls_markdown(path)[0]


_BINARY_PARSERS: dict[str, Callable[[str], str]] = {
    ".docx": extract_docx_markdown,
    ".xlsx": _xlsx_text,
    ".xls": _xls_text,
}


def convert_offer_path(path: str, filename: str, ext: str) -> SourceFile:
    """Convert one offer file on disk to marked Markdown (blocking; run it in a worker thread).

    Raises:
        UploadValidationError: 422 when the file is scanned/image-only, corrupt, not UTF-8 text,
            or yields no text at all. The message starts with ``filename``.
    """
    if ext == ".pdf":
        try:
            pages, page_count = extract_pdf_pages(path)
        except NoExtractableTextError as exc:
            raise UploadValidationError(
                _HTTP_UNPROCESSABLE,
                f"{filename}: this PDF has no extractable text layer (scanned or image-only); "
                "upload a text-based PDF or the source document",
            ) from exc
        except Exception as exc:
            raise UploadValidationError(
                _HTTP_UNPROCESSABLE, f"{filename}: could not be parsed as .pdf"
            ) from exc
        return SourceFile(name=filename, markdown=mark_pages(filename, pages), pages=page_count)

    if ext in TEXT_EXTENSIONS:
        body = _decode_text(path, filename)
    else:
        parser = _BINARY_PARSERS.get(ext)
        if parser is None:
            raise UploadValidationError(_HTTP_UNSUPPORTED, f"{filename}: unsupported offer type")
        try:
            body = parser(path)
        except Exception as exc:
            raise UploadValidationError(
                _HTTP_UNPROCESSABLE, f"{filename}: could not be parsed as {ext}"
            ) from exc
    if not body.strip():
        raise UploadValidationError(_HTTP_UNPROCESSABLE, f"{filename}: contains no text")
    if ext in _SPREADSHEET_EXTENSIONS and not _has_table(body):
        raise UploadValidationError(_HTTP_UNPROCESSABLE, f"{filename}: contains no data")
    return SourceFile(name=filename, markdown=mark_document(filename, body))


async def convert_offer(file: UploadFile, *, settings: Settings, kind: str = "offer") -> SourceFile:
    """Spool, validate and convert one uploaded offer; the temp copy is always deleted.

    Also converts an on-the-fly RFQ upload (``kind="RFQ"``), which accepts the same formats;
    ``kind`` only names the file's role in the messages.

    Raises:
        UploadValidationError: 415 (extension not allowed), 413 (too large), or 422 (magic
            mismatch / unparseable / no text). The detail names the offending file.
    """
    filename = file.filename or kind
    ext = normalize_extension(filename)
    if ext not in settings.ALLOWED_OFFER_EXTENSIONS:
        allowed = ", ".join(settings.ALLOWED_OFFER_EXTENSIONS)
        raise UploadValidationError(
            _HTTP_UNSUPPORTED,
            f"{filename}: unsupported {kind} type '{ext or filename}'; allowed: {allowed}",
        )
    try:
        async with spool_upload(
            file, ext=ext, settings=settings, check_magic=ext not in TEXT_EXTENSIONS
        ) as tmp_path:
            return await anyio.to_thread.run_sync(convert_offer_path, tmp_path, filename, ext)
    except UploadValidationError as exc:
        if exc.detail.startswith(f"{filename}:"):
            raise
        raise UploadValidationError(exc.status_code, f"{filename}: {exc.detail}") from exc


def convert_rfq_xlsx(filename: str, data: bytes) -> SourceFile:
    """Convert a stored RFQ Package ``.xlsx`` to marked Markdown (blocking; run in a thread).

    Raises:
        RfqConversionError: The bytes are not a readable workbook, or it holds no data.
    """
    fd, tmp_path = tempfile.mkstemp(suffix=".xlsx")
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
        try:
            markdown, _ = extract_xlsx_markdown(tmp_path)
        except Exception as exc:
            raise RfqConversionError(f"{filename} could not be read as .xlsx") from exc
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp_path)
    if not _has_table(markdown):
        raise RfqConversionError(f"{filename} contains no data")
    return SourceFile(name=filename, markdown=mark_document(filename, markdown))


def group_by_vendor(offers: Sequence[tuple[str, SourceFile]]) -> list[VendorPackage]:
    """Group ``(vendor, file)`` pairs into packages, in order of each vendor's first appearance."""
    grouped: dict[str, list[SourceFile]] = {}
    for vendor, source in offers:
        grouped.setdefault(vendor, []).append(source)
    return [VendorPackage(name=name, files=files) for name, files in grouped.items()]


def build_user_message(
    rfq: SourceFile,
    vendors: Sequence[VendorPackage],
    *,
    project_rules: str | None = None,
    title: str | None = None,
) -> str:
    """Assemble the user message in the TCM prompt's input format (its section I)."""
    blocks = [f"<rfq>\n{rfq.markdown}\n</rfq>"]
    blocks.extend(
        f'<vendor name="{vendor.name}">\n'
        + "\n\n".join(source.markdown for source in vendor.files)
        + "\n</vendor>"
        for vendor in vendors
    )
    if project_rules and project_rules.strip():
        blocks.append(f"<project_rules>\n{project_rules.strip()}\n</project_rules>")
    if title and title.strip():
        blocks.append(f'Use this exact "title": {title.strip()}')
    return "\n\n".join(blocks)
