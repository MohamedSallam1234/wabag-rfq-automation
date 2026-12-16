"""Builders for Technical Compliance Matrix test data (shared by service + API tests)."""

from app.schemas.compliance import TcmEvaluation, TcmMatrix, TcmRow, TcmStatus


def make_eval(vendor: str, status: TcmStatus = "Comply", confidence: int = 95) -> TcmEvaluation:
    """One evaluation with plausible TCM content."""
    return TcmEvaluation(
        vendor=vendor,
        offer="IP55 (motor)",
        status=status,
        reasoning="Req. type: Minimum (default). RFQ requires IP 54; vendor states IP55.",
        remarks="No action required.",
        source="offer.pdf - PDF p.9",
        confidence=confidence,
    )


def make_matrix(vendors: tuple[str, str] = ("AERZEN", "ROBUSCHI")) -> TcmMatrix:
    """A three-row, two-section matrix: Comply/Non-Comply, Review/Comply, and an N/A note line."""
    first, second = vendors
    return TcmMatrix(
        title="TECHNICAL COMPLIANCE MATRIX - TEST BLOWER",
        note="Test note.",
        vendors=list(vendors),
        rows=[
            TcmRow(
                section="PROCESS DATA",
                s_no="1",
                description="CAPACITY",
                uom="Nm3/h",
                requirement="5500 @ 20°C & 1.013 bar",
                evaluations=[make_eval(first), make_eval(second, "Non-Comply")],
            ),
            TcmRow(
                section="PROCESS DATA",
                s_no="2",
                description="DIFFERENTIAL PRESSURE",
                uom="mbar",
                requirement="800",
                evaluations=[make_eval(first, "Review", 80), make_eval(second)],
            ),
            TcmRow(
                section="NOTES",
                s_no="",
                description="VTF - Vendor to furnish",
                uom="",
                requirement="",
                evaluations=[make_eval(first, "N/A", 0), make_eval(second, "N/A", 0)],
            ),
        ],
    )
