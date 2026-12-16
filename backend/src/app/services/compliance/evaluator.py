"""Evaluate vendor offers against an RFQ: one LLM call → validated, coverage-checked matrix.

The prompt is designed for a single request carrying the RFQ and every vendor (rows are extracted
once and its self-audit 45A-C compares rule consistency across vendors). After parsing, a
deterministic coverage pass guarantees the renderer's contract — every row carries exactly one
evaluation per vendor, in ``vendors`` order — and reports anything it had to repair.
"""

import json
from collections.abc import Sequence
from dataclasses import dataclass, field

import anyio
from pydantic import ValidationError

from app.agents.llm.router import LLMRouter
from app.schemas.compliance import (
    ComplianceSummary,
    ComplianceVendorSummary,
    TcmEvaluation,
    TcmMatrix,
)
from app.services.compliance.renderer import render_tcm

MISSING_EVALUATION_REMARK = "Re-run evaluation: no evaluation returned for this vendor."


class TcmParseError(Exception):
    """The LLM response did not contain a JSON object that validates as a :class:`TcmMatrix`."""

    def __init__(self, message: str, raw: str = "") -> None:
        """Keep the raw response (when known) so the caller can save it for debugging."""
        super().__init__(message)
        self.raw = raw


@dataclass
class CoverageReport:
    """What :func:`check_coverage` found and repaired (empty lists = the model output was clean)."""

    vendor_list_fixed: bool = False
    filled: list[str] = field(default_factory=list)
    dropped: list[str] = field(default_factory=list)
    duplicates: list[str] = field(default_factory=list)
    reordered_rows: int = 0

    @property
    def clean(self) -> bool:
        """True when no repair was needed."""
        return not (
            self.vendor_list_fixed
            or self.filled
            or self.dropped
            or self.duplicates
            or self.reordered_rows
        )

    def summary(self) -> str:
        """One-line description of the repairs, for the run log and the matrix note."""
        if self.clean:
            return "Coverage check: every row has one evaluation per vendor."
        parts = []
        if self.vendor_list_fixed:
            parts.append("vendor list reset to the supplied vendor folders")
        if self.filled:
            parts.append(f"{len(self.filled)} missing evaluation(s) marked for re-run")
        if self.dropped:
            parts.append(f"{len(self.dropped)} evaluation(s) for unknown vendors dropped")
        if self.duplicates:
            parts.append(f"{len(self.duplicates)} duplicate evaluation(s) dropped")
        if self.reordered_rows:
            parts.append(f"{self.reordered_rows} row(s) reordered to the vendor order")
        return "Coverage check (application): " + "; ".join(parts) + "."


def parse_matrix(text: str) -> TcmMatrix:
    """Parse the first JSON object in ``text`` that validates as a :class:`TcmMatrix`.

    Same tolerant scan as ``app.services.rfq.generator.parse_generation``: skips surrounding prose,
    code fences, and intermediate JSON fragments in a reasoning stream.

    Raises:
        TcmParseError: No decodable JSON object, or none validates.
    """
    decoder = json.JSONDecoder()
    last_error: ValidationError | None = None
    for idx, ch in enumerate(text):
        if ch != "{":
            continue
        try:
            data, _ = decoder.raw_decode(text, idx)
        except json.JSONDecodeError:
            continue
        try:
            return TcmMatrix.model_validate(data)
        except ValidationError as exc:
            last_error = exc
    if last_error is not None:
        raise TcmParseError(f"the LLM response was not a valid TCM matrix: {last_error}")
    raise TcmParseError("no JSON object found in the LLM response")


def _missing(vendor: str) -> TcmEvaluation:
    return TcmEvaluation(
        vendor=vendor,
        offer="",
        status="Review",
        reasoning="",
        remarks=MISSING_EVALUATION_REMARK,
        source="",
        confidence=0,
    )


def check_coverage(matrix: TcmMatrix, vendors: Sequence[str]) -> CoverageReport:
    """Make every row hold exactly one evaluation per supplied vendor, in ``vendors`` order.

    Mutates ``matrix`` in place. Missing evaluations become an explicit application-generated
    Review (confidence 0) — never a guessed finding. Evaluations for unknown vendors and duplicates
    are dropped. A non-clean result is appended to ``matrix.note``.
    """
    report = CoverageReport()
    expected = list(vendors)
    if matrix.vendors != expected:
        report.vendor_list_fixed = True
        matrix.vendors = expected
    for row in matrix.rows:
        label = f"{row.s_no} {row.description}".strip()
        by_vendor: dict[str, TcmEvaluation] = {}
        for ev in row.evaluations:
            if ev.vendor not in expected:
                report.dropped.append(f"{label} / {ev.vendor}")
            elif ev.vendor in by_vendor:
                report.duplicates.append(f"{label} / {ev.vendor}")
            else:
                by_vendor[ev.vendor] = ev
        present = [ev.vendor for ev in row.evaluations if ev.vendor in by_vendor]
        if len(by_vendor) == len(expected) and present != expected:
            report.reordered_rows += 1
        ordered = []
        for vendor in expected:
            if vendor not in by_vendor:
                report.filled.append(f"{label} / {vendor}")
                ordered.append(_missing(vendor))
            else:
                ordered.append(by_vendor[vendor])
        row.evaluations = ordered
    if not report.clean:
        matrix.note = f"{matrix.note} {report.summary()}".strip()
    return report


def summarize(matrix: TcmMatrix, report: CoverageReport) -> ComplianceSummary:
    """Count each vendor's statuses across all rows (call after :func:`check_coverage`)."""
    counts = {
        vendor: dict.fromkeys(("Comply", "Review", "Non-Comply", "N/A"), 0)
        for vendor in matrix.vendors
    }
    for row in matrix.rows:
        for ev in row.evaluations:
            counts[ev.vendor][ev.status] += 1
    return ComplianceSummary(
        title=matrix.title,
        note=matrix.note,
        rows_total=len(matrix.rows),
        vendors=[
            ComplianceVendorSummary(
                vendor=vendor,
                comply=by_status["Comply"],
                review=by_status["Review"],
                non_comply=by_status["Non-Comply"],
                na=by_status["N/A"],
            )
            for vendor, by_status in counts.items()
        ],
        coverage_repaired=not report.clean,
        coverage_note=None if report.clean else report.summary(),
    )


async def evaluate_compliance(
    *, llm: LLMRouter, user_message: str, vendors: Sequence[str]
) -> tuple[TcmMatrix, CoverageReport, bytes]:
    """Run the single TCM call, then parse, coverage-check and render the matrix to ``.xlsx``.

    The TCM prompt is the router's system prompt (see :mod:`app.services.compliance.llm`), so
    only the assembled user message is sent. Rendering runs off the event loop.

    Raises:
        TcmParseError: The response is not a valid matrix (the raw text is on ``exc.raw``).
        app.agents.llm.router.LLMTransientError / LLMFatalError: On LLM failures.
    """
    text = await llm.ask(user_message, task_instructions=None)
    try:
        matrix = parse_matrix(text)
    except TcmParseError as exc:
        raise TcmParseError(str(exc), raw=text) from exc
    report = check_coverage(matrix, vendors)
    xlsx_bytes: bytes = await anyio.to_thread.run_sync(render_tcm, matrix)
    return matrix, report, xlsx_bytes
