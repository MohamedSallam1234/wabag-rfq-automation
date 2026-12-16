"""Fill a TCM Excel template from a :class:`TcmMatrix` (typed port of reference ``render_tcm.py``).

Template layout (as in the South MED blower matrix)::

    row 1  title (merged)            row 2  note (merged)
    row 3  block headers             row 4  column headers
    row 5  first section heading     row 6  first data row   <- styles are copied from these
    A-D RFQ columns, E separator, then 6 columns + 1 separator per vendor slot (from F).

No real template ships with the app, so :func:`build_default_template` creates one with that exact
layout in code; a real styled template can be passed instead and its styles are used as-is.
"""

import copy
import io
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.workbook import Workbook

from app.schemas.compliance import TcmEvaluation, TcmMatrix

FIRST_VENDOR_COL = 6  # F
BLOCK_WIDTH = 7  # 6 data columns + 1 separator
MIN_VENDOR_SLOTS = 4
VENDOR_FIELDS = ["offer", "status", "reasoning", "remarks", "source", "confidence"]
VENDOR_HEADERS = [
    "VENDOR OFFER",
    "STATUS",
    "REASONING",
    "TECHNICAL REMARKS",
    "VENDOR SOURCE",
    "CONFIDENCE %",
]
RFQ_HEADERS = ["S.NO.", "DESCRIPTION", "UOM", "REQUIREMENT"]
STATUS_FILL = {
    "Comply": "FFC6EFCE",  # green
    "Review": "FFFFEB9C",  # yellow
    "Non-Comply": "FFFFC7CE",  # red
}
_HEADING_ROW = 5  # first body row of the template; the data-row style is on the next row
_SECTION_ROW_HEIGHT = 27
_DATA_ROW_HEIGHT = 55

_HEADER_FILL = PatternFill("solid", fgColor="FF1F4E78")
_SUBHEADER_FILL = PatternFill("solid", fgColor="FFDDEBF7")
_SECTION_FILL = PatternFill("solid", fgColor="FFD9D9D9")
_SEPARATOR_FILL = PatternFill("solid", fgColor="FF808080")
_THIN = Side(style="thin", color="FF808080")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_WRAP_TOP = Alignment(wrap_text=True, vertical="top")
_CENTER = Alignment(wrap_text=True, horizontal="center", vertical="center")
_RFQ_WIDTHS = [8, 34, 12, 30]
_VENDOR_WIDTHS = [30, 12, 40, 34, 28, 12, 2]


def _is_separator(col: int) -> bool:
    """Column E and the last column of every vendor block are separators."""
    return col == FIRST_VENDOR_COL - 1 or (
        col >= FIRST_VENDOR_COL and (col - FIRST_VENDOR_COL) % BLOCK_WIDTH == BLOCK_WIDTH - 1
    )


def build_default_template() -> Workbook:
    """Create a TCM template with the layout :func:`render` expects (one styled vendor block)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "TCM"
    last_col = FIRST_VENDOR_COL + BLOCK_WIDTH - 1

    ws["A1"] = "TECHNICAL COMPLIANCE MATRIX"
    ws["A1"].font = Font(bold=True, size=14)
    ws["A2"].alignment = _WRAP_TOP
    ws.merge_cells(f"A1:{get_column_letter(last_col)}1")
    ws.merge_cells(f"A2:{get_column_letter(last_col)}2")
    ws.row_dimensions[2].height = 45

    ws.merge_cells("A3:D3")
    ws["A3"] = "RFQ REQUIREMENTS"
    ws["A3"].font = Font(bold=True, color="FFFFFFFF")
    ws["A3"].fill = _HEADER_FILL
    ws["A3"].alignment = _CENTER
    ws.cell(3, FIRST_VENDOR_COL).font = Font(bold=True, color="FFFFFFFF")
    ws.cell(3, FIRST_VENDOR_COL).fill = _HEADER_FILL
    ws.cell(3, FIRST_VENDOR_COL).alignment = _CENTER

    for col in range(1, last_col + 1):
        letter = get_column_letter(col)
        header = ws.cell(4, col)
        section = ws.cell(5, col)
        data = ws.cell(6, col)
        if _is_separator(col):
            for cell in (header, section, data):
                cell.fill = _SEPARATOR_FILL
            ws.column_dimensions[letter].width = 2
            continue
        if col < FIRST_VENDOR_COL:
            header.value = RFQ_HEADERS[col - 1]
            ws.column_dimensions[letter].width = _RFQ_WIDTHS[col - 1]
        else:
            k = col - FIRST_VENDOR_COL
            header.value = VENDOR_HEADERS[k]
            ws.column_dimensions[letter].width = _VENDOR_WIDTHS[k]
        header.font = Font(bold=True)
        header.fill = _SUBHEADER_FILL
        header.alignment = _CENTER
        header.border = _BORDER
        section.font = Font(bold=True)
        section.fill = _SECTION_FILL
        section.border = _BORDER
        section.alignment = Alignment(vertical="center")
        data.alignment = _WRAP_TOP
        data.border = _BORDER
    ws.row_dimensions[4].height = 30
    ws.freeze_panes = "E5"
    return wb


def _cell_value(text: str) -> int | str | None:
    """Write plain integers (e.g. ``'800'``) as numbers, like the original template."""
    if not text:
        return None
    try:
        return int(text) if text.lstrip("-").isdigit() else text
    except ValueError:
        return text


def _template_col(col: int) -> int:
    """Map any column to the matching column of the first vendor block."""
    if col < FIRST_VENDOR_COL:
        return col
    return FIRST_VENDOR_COL + (col - FIRST_VENDOR_COL) % BLOCK_WIDTH


def _write_vendor_headers(ws: Any, vendors: list[str], n_slots: int) -> None:
    """Style and label rows 3-4 for every vendor slot, copying the first block's look."""
    h3 = copy.copy(ws.cell(3, FIRST_VENDOR_COL)._style)
    h4 = {k: copy.copy(ws.cell(4, FIRST_VENDOR_COL + k)._style) for k in range(BLOCK_WIDTH)}
    widths = {
        k: ws.column_dimensions[get_column_letter(FIRST_VENDOR_COL + k)].width
        for k in range(BLOCK_WIDTH)
    }
    merged = {str(m) for m in ws.merged_cells.ranges}
    for i in range(n_slots):
        c0 = FIRST_VENDOR_COL + i * BLOCK_WIDTH
        for k in range(BLOCK_WIDTH):
            col = c0 + k
            ws.column_dimensions[get_column_letter(col)].width = widths[k]
            ws.cell(4, col)._style = copy.copy(h4[k])
            if k < len(VENDOR_HEADERS):
                ws.cell(4, col).value = VENDOR_HEADERS[k]
        rng = f"{get_column_letter(c0)}3:{get_column_letter(c0 + len(VENDOR_FIELDS) - 1)}3"
        if rng not in merged:
            ws.merge_cells(rng)
        ws.cell(3, c0)._style = copy.copy(h3)
        name = vendors[i] if i < len(vendors) else None
        ws.cell(3, c0).value = (
            f"{name} OFFER EVALUATION" if name else f"VENDOR {i + 1} \u2013 NOT SUBMITTED"
        )


def _write_evaluation(ws: Any, r: int, c0: int, ev: TcmEvaluation) -> None:
    """Write one vendor's six cells for a row (an N/A informational line stays empty)."""
    for k, field in enumerate(VENDOR_FIELDS):
        cell = ws.cell(r, c0 + k)
        if ev.status == "N/A":
            cell.value = None
            continue
        value = getattr(ev, field)
        if field == "confidence":
            cell.value = value / 100
            cell.number_format = "0%"
        else:
            cell.value = value or None
        if field == "status" and value in STATUS_FILL:
            cell.fill = PatternFill("solid", fgColor=STATUS_FILL[value])


def _restyle_row(ws: Any, r: int, last_col: int, styles: dict[int, Any]) -> None:
    for col in range(1, last_col + 1):
        ws.cell(r, col)._style = copy.copy(styles[_template_col(col)])


def _fill(ws: Any, matrix: TcmMatrix) -> None:
    """Write title, note, vendor block headers and body rows into the template sheet."""
    n_slots = max(MIN_VENDOR_SLOTS, len(matrix.vendors))
    last_col = FIRST_VENDOR_COL + n_slots * BLOCK_WIDTH - 2
    styled_cols = range(1, FIRST_VENDOR_COL + BLOCK_WIDTH)
    # Snapshot the heading-row and data-row styles before the template body is cleared.
    heading_style = {c: copy.copy(ws.cell(_HEADING_ROW, c)._style) for c in styled_cols}
    data_style = {c: copy.copy(ws.cell(_HEADING_ROW + 1, c)._style) for c in styled_cols}
    if ws.max_row >= _HEADING_ROW:
        ws.delete_rows(_HEADING_ROW, ws.max_row - _HEADING_ROW + 1)

    ws["A1"] = matrix.title
    ws["A2"] = matrix.note
    _write_vendor_headers(ws, matrix.vendors, n_slots)

    r = _HEADING_ROW
    current_section: str | None = None
    for row in matrix.rows:
        if row.section != current_section:
            current_section = row.section
            _restyle_row(ws, r, last_col, heading_style)
            ws.cell(r, 2).value = current_section
            ws.row_dimensions[r].height = _SECTION_ROW_HEIGHT
            r += 1

        _restyle_row(ws, r, last_col, data_style)
        ws.cell(r, 1).value = _cell_value(row.s_no)
        ws.cell(r, 2).value = row.description or None
        ws.cell(r, 3).value = row.uom or None
        ws.cell(r, 4).value = _cell_value(row.requirement)
        by_vendor = {ev.vendor: ev for ev in row.evaluations}
        for i, vendor in enumerate(matrix.vendors):
            if vendor in by_vendor:
                _write_evaluation(ws, r, FIRST_VENDOR_COL + i * BLOCK_WIDTH, by_vendor[vendor])
        ws.row_dimensions[r].height = _DATA_ROW_HEIGHT
        r += 1

    # Stretch the title / note merges across all vendor slots.
    for top in (1, 2):
        for m in list(ws.merged_cells.ranges):
            if m.min_row == top:
                ws.unmerge_cells(str(m))
        ws.merge_cells(f"A{top}:{get_column_letter(last_col)}{top}")


def render_tcm(matrix: TcmMatrix, template: Path | None = None) -> bytes:
    """Render the matrix into ``template`` (or the built-in default) and return ``.xlsx`` bytes."""
    wb = openpyxl.load_workbook(template) if template else build_default_template()
    _fill(wb.active, matrix)
    buffer = io.BytesIO()
    wb.save(buffer)
    return buffer.getvalue()
