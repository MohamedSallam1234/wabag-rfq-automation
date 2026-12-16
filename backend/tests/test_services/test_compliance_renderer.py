"""Tests for the TCM .xlsx renderer (built-in default template or a supplied styled template)."""

import io
from pathlib import Path
from typing import Any

import openpyxl
from openpyxl.utils import get_column_letter

from app.services.compliance.renderer import (
    BLOCK_WIDTH,
    FIRST_VENDOR_COL,
    STATUS_FILL,
    build_default_template,
    render_tcm,
)
from tests.mocks.tcm import make_eval, make_matrix


def _sheet(data: bytes) -> Any:
    return openpyxl.load_workbook(io.BytesIO(data)).active


def _col(vendor_index: int, field_index: int) -> int:
    return FIRST_VENDOR_COL + vendor_index * BLOCK_WIDTH + field_index


def test_render_default_template() -> None:
    matrix = make_matrix()
    ws = _sheet(render_tcm(matrix))

    assert ws["A1"].value == matrix.title
    assert ws["A2"].value == "Test note."
    assert ws.cell(3, _col(0, 0)).value == "AERZEN OFFER EVALUATION"
    assert ws.cell(3, _col(1, 0)).value == "ROBUSCHI OFFER EVALUATION"
    for slot in (2, 3):  # at least four vendor slots; unused ones are labelled
        header = ws.cell(3, _col(slot, 0)).value
        assert header.startswith(f"VENDOR {slot + 1}")
        assert header.endswith("NOT SUBMITTED")
    assert ws.cell(4, _col(3, 5)).value == "CONFIDENCE %"

    # row 5: section heading, rows 6-7: data, row 8: next section, row 9: N/A line
    assert ws.cell(5, 2).value == "PROCESS DATA"
    assert [ws.cell(6, c).value for c in (1, 2, 3)] == [1, "CAPACITY", "Nm3/h"]
    assert ws.cell(7, 4).value == 800  # plain integers are written as numbers
    assert ws.cell(6, _col(0, 1)).value == "Comply"
    assert ws.cell(6, _col(0, 1)).fill.fgColor.rgb == STATUS_FILL["Comply"]
    assert ws.cell(6, _col(1, 1)).fill.fgColor.rgb == STATUS_FILL["Non-Comply"]
    assert ws.cell(7, _col(0, 1)).fill.fgColor.rgb == STATUS_FILL["Review"]
    assert ws.cell(6, _col(0, 5)).value == 0.95
    assert ws.cell(6, _col(0, 5)).number_format == "0%"
    assert ws.cell(8, 2).value == "NOTES"
    assert ws.cell(9, 2).value == "VTF - Vendor to furnish"
    assert all(ws.cell(9, _col(0, k)).value is None for k in range(6))

    last_col = FIRST_VENDOR_COL + 4 * BLOCK_WIDTH - 2
    merged = {str(m) for m in ws.merged_cells.ranges}
    assert f"A1:{get_column_letter(last_col)}1" in merged
    assert ws.freeze_panes == "E5"


def test_more_than_four_vendors_grow_slots() -> None:
    matrix = make_matrix()
    names = ["V1", "V2", "V3", "V4", "V5"]
    matrix.vendors = names
    for row in matrix.rows:
        row.evaluations = [make_eval(n) for n in names]
    ws = _sheet(render_tcm(matrix))
    assert ws.cell(3, _col(4, 0)).value == "V5 OFFER EVALUATION"
    assert ws.cell(6, _col(4, 1)).value == "Comply"
    assert ws.cell(4, _col(4, 0)).value == "VENDOR OFFER"


def test_render_with_template_file(tmp_path: Path) -> None:
    template = tmp_path / "TCM Template.xlsx"
    wb = build_default_template()
    wb.active["A1"] = "OLD TITLE"
    wb.active.cell(6, 2).value = "old body row"
    wb.save(template)
    matrix = make_matrix()
    ws = _sheet(render_tcm(matrix, template))
    assert ws["A1"].value == matrix.title
    assert ws.cell(5, 2).value == "PROCESS DATA"
    assert ws.max_row == 9  # the template's old body was cleared


def test_text_s_no_and_missing_vendor_evaluation_left_blank() -> None:
    matrix = make_matrix()
    matrix.rows[0].s_no = "3a"
    matrix.rows[0].evaluations = matrix.rows[0].evaluations[:1]  # no ROBUSCHI evaluation
    ws = _sheet(render_tcm(matrix))
    assert ws.cell(6, 1).value == "3a"
    assert ws.cell(6, _col(1, 1)).value is None
