"""Tests for converting the RFQ Package + on-the-fly offers to page-marked Markdown."""

import io

import docx
import openpyxl
import pymupdf
import pytest
import xlwt
from fastapi import UploadFile

from app.core.config import Settings, get_settings
from app.schemas.rfq import RFQField, RFQGeneration, RFQSection
from app.services.compliance.ingest import (
    RfqConversionError,
    SourceFile,
    VendorPackage,
    build_user_message,
    convert_offer,
    convert_rfq_xlsx,
    group_by_vendor,
    mark_document,
    mark_pages,
)
from app.services.ingestion.validation import UploadValidationError
from app.services.rfq.renderer import render_xlsx


# --------------------------------------------------------------------------- #
# Builders
# --------------------------------------------------------------------------- #
def _settings(**overrides: object) -> Settings:
    return get_settings().model_copy(update=overrides)


def _upload(filename: str, data: bytes) -> UploadFile:
    return UploadFile(file=io.BytesIO(data), filename=filename)


def _pdf_bytes(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        page = doc.new_page()
        if text:
            page.insert_text((72, 72), text)
    data: bytes = doc.tobytes()
    doc.close()
    return data


def _docx_bytes(text: str) -> bytes:
    document = docx.Document()
    document.add_heading("Technical offer", level=1)
    document.add_paragraph(text)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def _xlsx_bytes(rows: list[list[object]]) -> bytes:
    workbook = openpyxl.Workbook()
    for row in rows:
        workbook.active.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def _xls_bytes(rows: list[list[object]]) -> bytes:
    book = xlwt.Workbook()
    sheet = book.add_sheet("Offer")
    for r, row in enumerate(rows):
        for c, value in enumerate(row):
            sheet.write(r, c, value)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


# --------------------------------------------------------------------------- #
# Markers
# --------------------------------------------------------------------------- #
def test_mark_pages_and_document() -> None:
    assert mark_pages("a.pdf", ["one ", "two"]) == (
        '<<<DOC id="a.pdf" PAGE="1">>>\none\n\n<<<DOC id="a.pdf" PAGE="2">>>\ntwo'
    )
    assert mark_document("b.md", "  body  ") == '<<<DOC id="b.md">>>\nbody'


# --------------------------------------------------------------------------- #
# convert_offer — accepted formats
# --------------------------------------------------------------------------- #
async def test_pdf_offer_gets_one_marker_per_page() -> None:
    data = _pdf_bytes(["Capacity 5500 Nm3/h at 20 C", "Motor enclosure IP55 class F"])
    src = await convert_offer(_upload("offer.pdf", data), settings=_settings())
    assert src.pages == 2
    first = src.markdown.index('<<<DOC id="offer.pdf" PAGE="1">>>')
    second = src.markdown.index('<<<DOC id="offer.pdf" PAGE="2">>>')
    assert first < src.markdown.index("5500") < second < src.markdown.index("IP55")


@pytest.mark.parametrize(
    ("filename", "data", "expected"),
    [
        ("offer.docx", _docx_bytes("Casing EN-GJL-250"), "EN-GJL-250"),
        ("offer.xlsx", _xlsx_bytes([["Item", "Value"], ["Speed", "1480 rpm"]]), "1480 rpm"),
        ("offer.xls", _xls_bytes([["Item", "Value"], ["Motor", "132 kW"]]), "132 kW"),
        ("notes.md", b"# Scope\nV-belt guard included", "V-belt guard included"),
        ("notes.txt", b"\xef\xbb\xbfNoise 82 dB(A)", "Noise 82 dB(A)"),  # UTF-8 BOM stripped
    ],
    ids=["docx", "xlsx", "xls", "md", "txt-with-bom"],
)
async def test_pageless_offers_get_single_marker(filename: str, data: bytes, expected: str) -> None:
    src = await convert_offer(_upload(filename, data), settings=_settings())
    assert src.pages == 0
    assert src.markdown.startswith(f'<<<DOC id="{filename}">>>\n')
    assert expected in src.markdown
    assert chr(0xFEFF) not in src.markdown


# --------------------------------------------------------------------------- #
# convert_offer — rejections (detail always names the file)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("filename", ["offer.doc", "scan.png", "no_extension"])
async def test_unsupported_offer_type_is_415(filename: str) -> None:
    with pytest.raises(UploadValidationError) as info:
        await convert_offer(_upload(filename, b"data"), settings=_settings())
    assert info.value.status_code == 415
    assert info.value.detail.startswith(f"{filename}:")
    assert ".pdf" in info.value.detail  # the allowed list is shown


async def test_kind_names_the_file_role_in_the_415() -> None:
    with pytest.raises(UploadValidationError) as info:
        await convert_offer(_upload("rfq.doc", b"data"), settings=_settings(), kind="RFQ")
    assert info.value.detail.startswith("rfq.doc: unsupported RFQ type")


@pytest.mark.parametrize(
    ("filename", "data", "message"),
    [
        ("scan.pdf", _pdf_bytes([""]), "no extractable text layer"),
        ("broken.pdf", b"%PDF-1.7 not really a pdf", "could not be parsed as .pdf"),
        ("fake.pdf", _docx_bytes("x"), "not a valid .pdf"),  # magic-byte mismatch
        ("broken.docx", b"PK\x03\x04 not a zip", "could not be parsed as .docx"),
        ("binary.md", b"abc\x00def", "is not a text file"),
        ("latin1.txt", "Größe".encode("latin-1"), "is not valid UTF-8"),
        ("empty.md", b"   \n", "contains no text"),
        ("empty.xlsx", _xlsx_bytes([]), "contains no data"),
    ],
    ids=[
        "scanned-pdf",
        "corrupt-pdf",
        "magic-mismatch",
        "corrupt-docx",
        "nul-bytes",
        "latin1",
        "blank-text",
        "empty-xlsx",
    ],
)
async def test_unreadable_offer_is_422(filename: str, data: bytes, message: str) -> None:
    with pytest.raises(UploadValidationError) as info:
        await convert_offer(_upload(filename, data), settings=_settings())
    assert info.value.status_code == 422
    assert info.value.detail.startswith(f"{filename}:")
    assert message in info.value.detail


async def test_oversized_offer_is_413() -> None:
    with pytest.raises(UploadValidationError) as info:
        await convert_offer(_upload("big.md", b"x" * 10), settings=_settings(MAX_UPLOAD_SIZE_MB=0))
    assert info.value.status_code == 413
    assert info.value.detail.startswith("big.md:")


# --------------------------------------------------------------------------- #
# RFQ Package conversion
# --------------------------------------------------------------------------- #
def test_convert_rfq_package_xlsx() -> None:
    generation = RFQGeneration(
        equipment_tag="BL-101",
        sections=[
            RFQSection(
                title="Process Data",
                fields=[RFQField(field="Capacity", value=5500, unit="Nm3/h", status="extracted")],
            )
        ],
    )
    src = convert_rfq_xlsx("RFQ_blower.xlsx", render_xlsx(generation))
    assert src.markdown.startswith('<<<DOC id="RFQ_blower.xlsx">>>\n')
    assert "Capacity" in src.markdown
    assert "Nm3/h" in src.markdown


def test_convert_rfq_rejects_unreadable_and_empty_workbooks() -> None:
    with pytest.raises(RfqConversionError, match="could not be read"):
        convert_rfq_xlsx("RFQ.xlsx", b"not a workbook")
    with pytest.raises(RfqConversionError, match="contains no data"):
        convert_rfq_xlsx("RFQ.xlsx", _xlsx_bytes([]))


# --------------------------------------------------------------------------- #
# Grouping + message assembly
# --------------------------------------------------------------------------- #
def test_group_by_vendor_keeps_first_appearance_order() -> None:
    a1, r1, a2 = (SourceFile(n, n) for n in ("a1", "r1", "a2"))
    packages = group_by_vendor([("AERZEN", a1), ("ROBUSCHI", r1), ("AERZEN", a2)])
    assert [(p.name, [f.name for f in p.files]) for p in packages] == [
        ("AERZEN", ["a1", "a2"]),
        ("ROBUSCHI", ["r1"]),
    ]


def test_build_user_message() -> None:
    rfq = SourceFile("rfq.xlsx", '<<<DOC id="rfq.xlsx">>>\nIP 54')
    vendors = [
        VendorPackage(
            "AERZEN",
            [
                SourceFile("a.md", '<<<DOC id="a.md">>>\nIP55'),
                SourceFile("b.md", '<<<DOC id="b.md">>>\nF'),
            ],
        ),
        VendorPackage("ROBUSCHI", [SourceFile("r.md", '<<<DOC id="r.md">>>\nIP54')]),
    ]
    message = build_user_message(
        rfq, vendors, project_rules="  Flow tolerance +5%  ", title=" TCM - Kohafa "
    )
    assert message == (
        '<rfq>\n<<<DOC id="rfq.xlsx">>>\nIP 54\n</rfq>\n\n'
        '<vendor name="AERZEN">\n<<<DOC id="a.md">>>\nIP55\n\n<<<DOC id="b.md">>>\nF\n</vendor>\n\n'
        '<vendor name="ROBUSCHI">\n<<<DOC id="r.md">>>\nIP54\n</vendor>\n\n'
        "<project_rules>\nFlow tolerance +5%\n</project_rules>\n\n"
        'Use this exact "title": TCM - Kohafa'
    )
    plain = build_user_message(rfq, vendors, project_rules=" ", title="")
    assert "<project_rules>" not in plain
    assert "title" not in plain
