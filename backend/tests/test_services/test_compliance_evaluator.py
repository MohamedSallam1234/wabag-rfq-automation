"""Tests for TCM parsing, the deterministic coverage check, summarizing, and the single LLM call."""

import io

import openpyxl
import pytest

from app.agents.llm.router import LLMTransientError
from app.services.compliance.evaluator import (
    MISSING_EVALUATION_REMARK,
    TcmParseError,
    check_coverage,
    evaluate_compliance,
    parse_matrix,
    summarize,
)
from tests.mocks.tcm import make_eval, make_matrix


class _FakeLLM:
    def __init__(self, response: str = "", error: Exception | None = None) -> None:
        self.response = response
        self.error = error
        self.calls: list[tuple[str, str | None]] = []

    async def ask(self, user_message: str, task_instructions: str | None = None) -> str:
        self.calls.append((user_message, task_instructions))
        if self.error is not None:
            raise self.error
        return self.response


# --------------------------------------------------------------------------- #
# parse_matrix
# --------------------------------------------------------------------------- #
def test_parse_tolerates_prose_fences_and_intermediate_json() -> None:
    matrix = make_matrix()
    text = f'Thinking... {{"draft": true}} final:\n```json\n{matrix.model_dump_json()}\n```'
    assert parse_matrix(text) == matrix


def test_parse_errors() -> None:
    with pytest.raises(TcmParseError, match="no JSON object"):
        parse_matrix("no json here")
    with pytest.raises(TcmParseError, match="not a valid TCM matrix"):
        parse_matrix('{"title": "x"}')


# --------------------------------------------------------------------------- #
# check_coverage
# --------------------------------------------------------------------------- #
def test_coverage_clean() -> None:
    matrix = make_matrix()
    report = check_coverage(matrix, ["AERZEN", "ROBUSCHI"])
    assert report.clean
    assert report.summary() == "Coverage check: every row has one evaluation per vendor."
    assert matrix.note == "Test note."


def test_coverage_repairs_order_duplicates_unknown_and_missing() -> None:
    matrix = make_matrix()
    row0, row1, _ = matrix.rows
    row0.evaluations = [make_eval("ROBUSCHI"), make_eval("AERZEN")]  # wrong order
    row1.evaluations = [make_eval("AERZEN"), make_eval("AERZEN"), make_eval("GHOST")]
    matrix.vendors = ["ROBUSCHI", "AERZEN"]

    report = check_coverage(matrix, ["AERZEN", "ROBUSCHI"])

    assert report.vendor_list_fixed
    assert report.reordered_rows == 1
    assert report.duplicates == ["2 DIFFERENTIAL PRESSURE / AERZEN"]
    assert report.dropped == ["2 DIFFERENTIAL PRESSURE / GHOST"]
    assert report.filled == ["2 DIFFERENTIAL PRESSURE / ROBUSCHI"]
    assert matrix.vendors == ["AERZEN", "ROBUSCHI"]
    for row in matrix.rows:
        assert [ev.vendor for ev in row.evaluations] == ["AERZEN", "ROBUSCHI"]
    filled = row1.evaluations[1]
    assert (filled.status, filled.confidence, filled.remarks) == (
        "Review",
        0,
        MISSING_EVALUATION_REMARK,
    )
    assert matrix.note.startswith("Test note. Coverage check (application):")
    summary = report.summary()
    for fragment in ("vendor list reset", "marked for re-run", "unknown vendors", "duplicate"):
        assert fragment in summary


# --------------------------------------------------------------------------- #
# summarize
# --------------------------------------------------------------------------- #
def test_summarize_counts_statuses_per_vendor() -> None:
    matrix = make_matrix()
    summary = summarize(matrix, check_coverage(matrix, ["AERZEN", "ROBUSCHI"]))
    assert summary.rows_total == 3
    assert summary.title == matrix.title
    assert not summary.coverage_repaired
    assert summary.coverage_note is None
    aerzen, robuschi = summary.vendors
    assert (aerzen.vendor, aerzen.comply, aerzen.review, aerzen.non_comply, aerzen.na) == (
        "AERZEN",
        1,
        1,
        0,
        1,
    )
    assert (robuschi.comply, robuschi.review, robuschi.non_comply, robuschi.na) == (1, 0, 1, 1)


def test_summarize_reports_repairs() -> None:
    matrix = make_matrix()
    matrix.rows[0].evaluations.pop()
    summary = summarize(matrix, check_coverage(matrix, ["AERZEN", "ROBUSCHI"]))
    assert summary.coverage_repaired
    assert summary.coverage_note is not None
    assert "marked for re-run" in summary.coverage_note
    assert summary.vendors[1].review == 1  # the application-filled Review counts as Review


# --------------------------------------------------------------------------- #
# evaluate_compliance
# --------------------------------------------------------------------------- #
async def test_evaluate_makes_one_call_and_renders() -> None:
    matrix = make_matrix()
    llm = _FakeLLM(matrix.model_dump_json())

    result, report, xlsx = await evaluate_compliance(
        llm=llm,  # type: ignore[arg-type]
        user_message="<rfq>...</rfq>",
        vendors=["AERZEN", "ROBUSCHI"],
    )

    assert llm.calls == [("<rfq>...</rfq>", None)]  # the TCM prompt is the system prompt
    assert result == matrix
    assert report.clean
    sheet = openpyxl.load_workbook(io.BytesIO(xlsx)).active
    assert sheet["A1"].value == matrix.title


async def test_evaluate_parse_failure_keeps_raw_response() -> None:
    with pytest.raises(TcmParseError) as info:
        await evaluate_compliance(
            llm=_FakeLLM("sorry, no matrix"),  # type: ignore[arg-type]
            user_message="m",
            vendors=["A"],
        )
    assert info.value.raw == "sorry, no matrix"


async def test_evaluate_propagates_llm_errors() -> None:
    with pytest.raises(LLMTransientError):
        await evaluate_compliance(
            llm=_FakeLLM(error=LLMTransientError("429")),  # type: ignore[arg-type]
            user_message="m",
            vendors=["A"],
        )
