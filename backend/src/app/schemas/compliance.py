"""Pydantic schemas for the Technical Compliance Matrix (TCM): LLM contract + API response.

``TcmMatrix`` (and its nested models) mirrors ``services/compliance/tcm_matrix.schema.json`` — the
JSON object the TCM v5.2 system prompt returns (its section O). Every model forbids extra keys
(``additionalProperties: false``) and every key is required, so a response that drifts from the
contract fails validation instead of being silently coerced. ``ComplianceMatrixResponse`` is what
the endpoint returns: the persisted matrix document plus a per-vendor status summary.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.document import DocumentRead

TcmStatus = Literal["Comply", "Review", "Non-Comply", "N/A"]


class TcmEvaluation(BaseModel):
    """One vendor's evaluation of one RFQ row."""

    model_config = ConfigDict(extra="forbid")

    vendor: str
    offer: str
    status: TcmStatus
    reasoning: str
    remarks: str
    source: str
    confidence: int = Field(ge=0, le=100)


class TcmRow(BaseModel):
    """One RFQ requirement row, copied verbatim from the RFQ, with one evaluation per vendor."""

    model_config = ConfigDict(extra="forbid")

    section: str
    s_no: str
    description: str
    uom: str
    requirement: str
    evaluations: list[TcmEvaluation]


class TcmMatrix(BaseModel):
    """The full technical compliance matrix returned by the LLM."""

    model_config = ConfigDict(extra="forbid")

    title: str
    note: str
    vendors: list[str]
    rows: list[TcmRow]


class ComplianceVendorSummary(BaseModel):
    """Status counts for one vendor across every matrix row."""

    vendor: str
    comply: int
    review: int
    non_comply: int
    na: int


class ComplianceSummary(BaseModel):
    """Headline figures for a generated matrix (shown in the UI after generation)."""

    title: str
    note: str
    rows_total: int
    vendors: list[ComplianceVendorSummary]
    #: True when the application had to repair the model's coverage (see the coverage note).
    coverage_repaired: bool
    coverage_note: str | None = None


class ComplianceMatrixResponse(BaseModel):
    """API response for a generation request: the persisted matrix document + a summary."""

    document: DocumentRead
    summary: ComplianceSummary
