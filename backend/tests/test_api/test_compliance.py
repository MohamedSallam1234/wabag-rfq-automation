"""Tests for the compliance-matrix endpoint (an RFQ + on-the-fly offers → one LLM call)."""

import uuid
from collections.abc import Iterator
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pymupdf
import pytest
from fastapi.testclient import TestClient
from storage3.utils import StorageException

from app.agents.llm.router import LLMFatalError, LLMTransientError
from app.api.deps import get_db, get_storage, get_tcm_router
from app.core.config import get_settings
from app.main import app
from app.models.document import Document
from app.models.project import Project
from app.schemas.rfq import RFQField, RFQGeneration, RFQSection
from app.services.rfq.renderer import render_xlsx
from tests.mocks.tcm import make_matrix

_XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


# --------------------------------------------------------------------------- #
# Fixtures / fakes
# --------------------------------------------------------------------------- #
def _rfq_package_bytes() -> bytes:
    generation = RFQGeneration(
        equipment_tag="BL-101",
        sections=[
            RFQSection(
                title="Process Data",
                fields=[RFQField(field="Capacity", value=5500, unit="Nm3/h", status="extracted")],
            )
        ],
    )
    return render_xlsx(generation)


def _pdf_bytes(pages: list[str]) -> bytes:
    doc = pymupdf.open()
    for text in pages:
        doc.new_page().insert_text((72, 72), text)
    data: bytes = doc.tobytes()
    doc.close()
    return data


async def _fake_refresh(instance: object, *_: object, **__: object) -> None:
    now = datetime.now(UTC)
    for attr in ("created_at", "updated_at"):
        if getattr(instance, attr, None) is None:
            setattr(instance, attr, now)


def _make_project() -> Project:
    now = datetime.now(UTC)
    return Project(id=uuid.uuid4(), name="P", created_at=now, updated_at=now)


def _make_rfq_doc(project: Project, *, doc_type: str = "RFQ Package") -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        project_id=project.id,
        original_filename="RFQ_aeration_blower.xlsx",
        storage_bucket="rfq-documents",
        storage_path=f"projects/{project.id}/documents/d/RFQ_aeration_blower.xlsx",
        doc_type=doc_type,
    )


def _make_session(project: Project | None, rfq_doc: SimpleNamespace | None) -> MagicMock:
    async def get(model: type, _id: uuid.UUID) -> object:
        return project if model is Project else rfq_doc

    session = MagicMock()
    session.get = AsyncMock(side_effect=get)
    session.flush = AsyncMock()
    session.refresh = AsyncMock(side_effect=_fake_refresh)
    session.close = AsyncMock()
    return session


def _make_storage(rfq_bytes: bytes | None = None) -> tuple[MagicMock, MagicMock]:
    storage = MagicMock()
    proxy = MagicMock()
    proxy.download = AsyncMock(return_value=rfq_bytes or _rfq_package_bytes())
    proxy.upload = AsyncMock(return_value={"path": "p"})
    proxy.remove = AsyncMock(return_value=[])
    storage.from_ = MagicMock(return_value=proxy)
    return storage, proxy


class _FakeLLM:
    """Stand-in for the TCM LLMRouter (records each ``ask`` call)."""

    def __init__(self, response: str | None = None, error: Exception | None = None) -> None:
        self._response = response
        self._error = error
        self.calls: list[tuple[str, str | None]] = []

    async def ask(self, user_message: str, task_instructions: str | None = None) -> str:
        self.calls.append((user_message, task_instructions))
        if self._error is not None:
            raise self._error
        assert self._response is not None
        return self._response


def _override(session: MagicMock, storage: MagicMock, llm: _FakeLLM, **settings: object) -> None:
    app.dependency_overrides[get_db] = lambda: session
    app.dependency_overrides[get_storage] = lambda: storage
    app.dependency_overrides[get_tcm_router] = lambda: llm
    if settings:
        patched = get_settings().model_copy(update=settings)
        app.dependency_overrides[get_settings] = lambda: patched


@pytest.fixture(autouse=True)
def _clear_overrides() -> Iterator[None]:
    yield
    app.dependency_overrides.clear()


_DEFAULT_OFFERS: list[tuple[str, str, bytes]] = [
    ("AERZEN", "datasheet.pdf", _pdf_bytes(["Capacity 5500 Nm3/h", "Motor IP55 class F 7.5 kW"])),
    ("ROBUSCHI", "offer.md", b"# Robuschi\nBlock speed 1660 rpm"),
    ("AERZEN", "scope.md", b"V-belt drive included"),
]


def _post(
    client: TestClient,
    project_id: uuid.UUID,
    rfq_id: uuid.UUID | None,
    offers: list[tuple[str, str, bytes]] | None = None,
    *,
    vendors: list[str] | None = None,
    title: str | None = "TCM - Kohafa blower",
    rfq_file: tuple[str, bytes] | None = None,
) -> Any:
    offers = _DEFAULT_OFFERS if offers is None else offers
    files = [("offer_files", (name, data, "application/octet-stream")) for _, name, data in offers]
    if rfq_file is not None:
        files.append(("rfq_file", (rfq_file[0], rfq_file[1], "application/octet-stream")))
    data: dict[str, Any] = {
        "offer_vendors": vendors if vendors is not None else [v for v, _, _ in offers],
    }
    if rfq_id is not None:
        data["rfq_document_id"] = str(rfq_id)
    if title is not None:
        data["title"] = title
    return client.post(f"/api/v1/projects/{project_id}/compliance-matrices", files=files, data=data)


def _setup(
    llm: _FakeLLM | None = None, *, rfq_type: str = "RFQ Package", **settings: object
) -> tuple[Project, SimpleNamespace, MagicMock, MagicMock, _FakeLLM]:
    project = _make_project()
    rfq_doc = _make_rfq_doc(project, doc_type=rfq_type)
    session = _make_session(project, rfq_doc)
    storage, proxy = _make_storage()
    llm = llm or _FakeLLM(response=make_matrix().model_dump_json())
    _override(session, storage, llm, **settings)
    return project, rfq_doc, session, proxy, llm


# --------------------------------------------------------------------------- #
# Happy path
# --------------------------------------------------------------------------- #
def test_generate_matrix_returns_201_and_stores_only_the_matrix() -> None:
    project, rfq_doc, session, proxy, llm = _setup()

    response = _post(TestClient(app), project.id, rfq_doc.id)

    assert response.status_code == 201
    body = response.json()
    assert body["document"]["doc_type"] == "Compliance Matrix"
    assert body["document"]["original_filename"] == "TCM_RFQ_aeration_blower.xlsx"
    assert body["document"]["content_type"] == _XLSX_MIME
    summary = body["summary"]
    assert summary["rows_total"] == 3
    assert summary["coverage_repaired"] is False
    assert summary["coverage_note"] is None
    assert summary["vendors"] == [
        {"vendor": "AERZEN", "comply": 1, "review": 1, "non_comply": 0, "na": 1},
        {"vendor": "ROBUSCHI", "comply": 1, "review": 0, "non_comply": 1, "na": 1},
    ]

    # Only the selected RFQ Package is read — no other project document.
    proxy.download.assert_awaited_once_with(rfq_doc.storage_path)
    # Exactly one object is stored: the rendered matrix. Offers are never stored.
    proxy.upload.assert_awaited_once()
    stored_path, stored_bytes, opts = proxy.upload.call_args.args
    assert stored_path.startswith(f"projects/{project.id}/documents/")
    assert stored_path.endswith("TCM_RFQ_aeration_blower.xlsx")
    assert opts == {"content-type": _XLSX_MIME}
    assert stored_bytes.startswith(b"PK\x03\x04")
    session.add.assert_called_once()
    stored_doc = session.add.call_args.args[0]
    assert isinstance(stored_doc, Document)
    assert stored_doc.doc_type == "Compliance Matrix"
    session.close.assert_awaited()  # DB connection released before the long LLM call

    # One LLM call; the message follows the TCM input format, vendors in first-appearance order.
    assert len(llm.calls) == 1
    message, task = llm.calls[0]
    assert task is None
    assert message.startswith('<rfq>\n<<<DOC id="RFQ_aeration_blower.xlsx">>>')
    assert "Capacity" in message
    aerzen = message.index('<vendor name="AERZEN">')
    robuschi = message.index('<vendor name="ROBUSCHI">')
    assert aerzen < robuschi
    assert message.index('<<<DOC id="datasheet.pdf" PAGE="2">>>') < robuschi
    assert message.index('<<<DOC id="scope.md">>>') < robuschi  # grouped under AERZEN
    assert message.rstrip().endswith('Use this exact "title": TCM - Kohafa blower')


def test_coverage_repair_is_reported_in_summary() -> None:
    matrix = make_matrix()
    matrix.rows[0].evaluations.pop()  # the model forgot ROBUSCHI on row 1
    project, rfq_doc, *_ = _setup(_FakeLLM(response=matrix.model_dump_json()))

    response = _post(TestClient(app), project.id, rfq_doc.id)

    assert response.status_code == 201
    summary = response.json()["summary"]
    assert summary["coverage_repaired"] is True
    assert "marked for re-run" in summary["coverage_note"]
    assert summary["vendors"][1]["review"] == 1


def test_title_is_optional() -> None:
    project, rfq_doc, _, _, llm = _setup()
    response = _post(TestClient(app), project.id, rfq_doc.id, title=None)
    assert response.status_code == 201
    assert "Use this exact" not in llm.calls[0][0]


# --------------------------------------------------------------------------- #
# Not found / wrong document
# --------------------------------------------------------------------------- #
def test_missing_project_returns_404() -> None:
    project, rfq_doc, session, _, llm = _setup()
    session.get = AsyncMock(return_value=None)
    response = _post(TestClient(app), project.id, rfq_doc.id)
    assert response.status_code == 404
    assert response.json()["detail"] == "Project not found"
    assert llm.calls == []


def test_missing_rfq_document_returns_404() -> None:
    project = _make_project()
    session = _make_session(project, None)
    storage, _ = _make_storage()
    _override(session, storage, _FakeLLM(response="{}"))
    response = _post(TestClient(app), project.id, uuid.uuid4())
    assert response.status_code == 404
    assert response.json()["detail"] == "Document not found"


def test_rfq_document_of_another_project_returns_404() -> None:
    project, rfq_doc, *_ = _setup()
    rfq_doc.project_id = uuid.uuid4()
    response = _post(TestClient(app), project.id, rfq_doc.id)
    assert response.status_code == 404


def test_document_that_is_not_an_rfq_package_returns_422() -> None:
    project, rfq_doc, _, proxy, llm = _setup(rfq_type="Employer Technical Specifications")
    response = _post(TestClient(app), project.id, rfq_doc.id)
    assert response.status_code == 422
    assert "not a generated RFQ Package" in response.json()["detail"]
    proxy.download.assert_not_awaited()
    assert llm.calls == []


# --------------------------------------------------------------------------- #
# Form validation
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("vendors", "message"),
    [
        (["AERZEN", "ROBUSCHI"], "same count and order"),
        (["AERZEN", " ", "AERZEN"], "cannot be blank"),
        (["AERZEN", 'ROB"USCHI', "AERZEN"], "cannot contain"),
        (["AERZEN", "<b>", "AERZEN"], "cannot contain"),
        (["AERZEN", "aerzen", "AERZEN"], "differ only by case"),
        (["AERZEN", "R" * 101, "AERZEN"], "limited to 100"),
    ],
    ids=["count-mismatch", "blank", "quote", "angle-brackets", "case-collision", "too-long"],
)
def test_invalid_vendor_names_return_422(vendors: list[str], message: str) -> None:
    project, rfq_doc, _, _, llm = _setup()
    response = _post(TestClient(app), project.id, rfq_doc.id, vendors=vendors)
    assert response.status_code == 422
    assert message in response.json()["detail"]
    assert llm.calls == []


def test_vendor_names_are_trimmed() -> None:
    project, rfq_doc, _, _, llm = _setup()
    vendors = [" AERZEN ", "ROBUSCHI", "AERZEN"]
    assert _post(TestClient(app), project.id, rfq_doc.id, vendors=vendors).status_code == 201
    assert '<vendor name="AERZEN">' in llm.calls[0][0]


def test_too_many_vendors_returns_422() -> None:
    project, rfq_doc, *_ = _setup(TCM_MAX_VENDORS=1)
    response = _post(TestClient(app), project.id, rfq_doc.id)
    assert response.status_code == 422
    assert "At most 1 vendors" in response.json()["detail"]


def test_too_many_files_returns_422() -> None:
    project, rfq_doc, *_ = _setup(TCM_MAX_OFFER_FILES=2)
    response = _post(TestClient(app), project.id, rfq_doc.id)
    assert response.status_code == 422
    assert "At most 2 offer files" in response.json()["detail"]


def test_missing_offer_files_returns_422() -> None:
    project, rfq_doc, *_ = _setup()
    response = TestClient(app).post(
        f"/api/v1/projects/{project.id}/compliance-matrices",
        data={"rfq_document_id": str(rfq_doc.id), "offer_vendors": ["AERZEN"]},
    )
    assert response.status_code == 422


# --------------------------------------------------------------------------- #
# Offer conversion failures (nothing is called or stored)
# --------------------------------------------------------------------------- #
def test_unsupported_offer_type_returns_415() -> None:
    project, rfq_doc, _, proxy, llm = _setup()
    offers = [("AERZEN", "offer.doc", b"\xd0\xcf\x11\xe0legacy word")]
    response = _post(TestClient(app), project.id, rfq_doc.id, offers)
    assert response.status_code == 415
    assert response.json()["detail"].startswith("offer.doc:")
    assert llm.calls == []
    proxy.upload.assert_not_awaited()


def test_scanned_offer_returns_422_naming_the_file() -> None:
    project, rfq_doc, _, proxy, llm = _setup()
    blank = pymupdf.open()
    blank.new_page()
    offers = [("AERZEN", "scan.pdf", blank.tobytes())]
    response = _post(TestClient(app), project.id, rfq_doc.id, offers)
    assert response.status_code == 422
    assert response.json()["detail"].startswith("scan.pdf:")
    assert "no extractable text layer" in response.json()["detail"]
    assert llm.calls == []
    proxy.upload.assert_not_awaited()


def test_total_input_over_limit_returns_413() -> None:
    project, rfq_doc, _, _, llm = _setup(TCM_MAX_INPUT_CHARS=50)
    response = _post(TestClient(app), project.id, rfq_doc.id)
    assert response.status_code == 413
    assert "too large for one evaluation" in response.json()["detail"]
    assert llm.calls == []


# --------------------------------------------------------------------------- #
# RFQ Package read failures
# --------------------------------------------------------------------------- #
def test_rfq_download_failure_returns_502() -> None:
    project, rfq_doc, _, proxy, llm = _setup()
    proxy.download = AsyncMock(side_effect=StorageException("object missing"))
    response = _post(TestClient(app), project.id, rfq_doc.id)
    assert response.status_code == 502
    assert response.json()["detail"] == "Could not read the RFQ Package"
    assert llm.calls == []


def test_unreadable_rfq_package_returns_422() -> None:
    project, rfq_doc, _, proxy, llm = _setup()
    proxy.download = AsyncMock(return_value=b"not a workbook")
    response = _post(TestClient(app), project.id, rfq_doc.id)
    assert response.status_code == 422
    assert "could not be read as .xlsx" in response.json()["detail"]
    assert llm.calls == []


# --------------------------------------------------------------------------- #
# LLM failures
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize(
    ("llm", "code", "detail"),
    [
        (_FakeLLM(error=LLMTransientError("429")), 503, "LLM is unavailable"),
        (_FakeLLM(error=LLMFatalError("400")), 400, "LLM rejected the request"),
        (_FakeLLM(response="no json"), 502, "The model returned an invalid compliance matrix"),
        (
            _FakeLLM(response='{"title": "x"}'),
            502,
            "The model returned an invalid compliance matrix",
        ),
    ],
    ids=["transient", "fatal", "no-json", "invalid-json"],
)
def test_llm_failures_map_to_http_errors(llm: _FakeLLM, code: int, detail: str) -> None:
    project, rfq_doc, session, proxy, _ = _setup(llm)
    response = _post(TestClient(app), project.id, rfq_doc.id)
    assert response.status_code == code
    assert response.json()["detail"] == detail
    proxy.upload.assert_not_awaited()
    session.add.assert_not_called()


# --------------------------------------------------------------------------- #
# Output persistence
# --------------------------------------------------------------------------- #
def test_matrix_upload_failure_returns_502() -> None:
    project, rfq_doc, session, proxy, _ = _setup()
    proxy.upload = AsyncMock(side_effect=StorageException("bucket write rejected"))
    response = _post(TestClient(app), project.id, rfq_doc.id)
    assert response.status_code == 502
    assert response.json()["detail"] == "Could not store the compliance matrix"
    session.add.assert_not_called()


def test_persist_failure_removes_the_uploaded_matrix() -> None:
    project, rfq_doc, session, proxy, _ = _setup()
    session.flush = AsyncMock(side_effect=RuntimeError("db down"))
    with pytest.raises(RuntimeError, match="db down"):
        _post(TestClient(app), project.id, rfq_doc.id)
    stored_path = proxy.upload.call_args.args[0]
    proxy.remove.assert_awaited_once_with([stored_path])


def test_persist_failure_survives_cleanup_failure() -> None:
    project, rfq_doc, session, proxy, _ = _setup()
    session.flush = AsyncMock(side_effect=RuntimeError("db down"))
    proxy.remove = AsyncMock(side_effect=StorageException("remove failed"))
    with pytest.raises(RuntimeError, match="db down"):
        _post(TestClient(app), project.id, rfq_doc.id)


# --------------------------------------------------------------------------- #
# RFQ uploaded on the fly (instead of a generated RFQ Package)
# --------------------------------------------------------------------------- #
_RFQ_MD = (
    b"# Blower RFQ\n| S.No | Description | Requirement |\n|---|---|---|\n"
    b"| 1 | Speed | max 1500 rpm |"
)


def test_uploaded_rfq_is_used_and_never_stored() -> None:
    project, _, session, proxy, llm = _setup()

    response = _post(TestClient(app), project.id, None, rfq_file=("Reviewed RFQ.md", _RFQ_MD))

    assert response.status_code == 201
    assert response.json()["document"]["original_filename"] == "TCM_Reviewed_RFQ.xlsx"
    # No RFQ Package is read, and the only stored object is the rendered matrix.
    proxy.download.assert_not_awaited()
    proxy.upload.assert_awaited_once()
    assert proxy.upload.call_args.args[0].endswith("TCM_Reviewed_RFQ.xlsx")
    assert session.add.call_args.args[0].doc_type == "Compliance Matrix"
    session.close.assert_awaited()
    message, _ = llm.calls[0]
    assert message.startswith('<rfq>\n<<<DOC id="Reviewed RFQ.md">>>')
    assert "max 1500 rpm" in message
    assert message.index("max 1500 rpm") < message.index('<vendor name="AERZEN">')


def test_uploaded_pdf_rfq_carries_page_markers() -> None:
    project, _, _, _, llm = _setup()
    pdf = _pdf_bytes(["Section 1 Process data", "Section 2 Motor IP55"])

    response = _post(TestClient(app), project.id, None, rfq_file=("rfq.pdf", pdf))

    assert response.status_code == 201
    message, _ = llm.calls[0]
    rfq_block = message[: message.index("</rfq>")]
    assert '<<<DOC id="rfq.pdf" PAGE="1">>>' in rfq_block
    assert '<<<DOC id="rfq.pdf" PAGE="2">>>' in rfq_block


@pytest.mark.parametrize(
    ("use_package", "use_upload", "detail"),
    [
        (False, False, "Choose a generated RFQ Package or upload an RFQ file"),
        (True, True, "Choose a generated RFQ Package or upload an RFQ file, not both"),
    ],
    ids=["neither", "both"],
)
def test_exactly_one_rfq_source_is_required(
    use_package: bool, use_upload: bool, detail: str
) -> None:
    project, rfq_doc, _, proxy, llm = _setup()
    response = _post(
        TestClient(app),
        project.id,
        rfq_doc.id if use_package else None,
        rfq_file=("rfq.md", _RFQ_MD) if use_upload else None,
    )
    assert response.status_code == 422
    assert response.json()["detail"] == detail
    assert llm.calls == []
    proxy.download.assert_not_awaited()


def test_unsupported_rfq_type_returns_415() -> None:
    project, _, _, proxy, llm = _setup()
    response = _post(TestClient(app), project.id, None, rfq_file=("rfq.doc", b"\xd0\xcf\x11\xe0"))
    assert response.status_code == 415
    assert response.json()["detail"].startswith("rfq.doc: unsupported RFQ type")
    assert llm.calls == []
    proxy.upload.assert_not_awaited()


@pytest.mark.parametrize(
    ("name", "data", "fragment"),
    [
        ("rfq.pdf", b"not a pdf at all", "rfq.pdf:"),
        ("rfq.md", b"\xff\xfe\x00bad", "rfq.md:"),
        ("rfq.md", b"", "rfq.md:"),
    ],
    ids=["corrupt-pdf", "binary-text", "empty"],
)
def test_unreadable_uploaded_rfq_returns_422(name: str, data: bytes, fragment: str) -> None:
    project, _, _, proxy, llm = _setup()
    response = _post(TestClient(app), project.id, None, rfq_file=(name, data))
    assert response.status_code == 422
    assert response.json()["detail"].startswith(fragment)
    assert llm.calls == []
    proxy.upload.assert_not_awaited()


def test_uploaded_rfq_for_missing_project_returns_404() -> None:
    _, _, _, _, llm = _setup()
    app.dependency_overrides[get_db] = lambda: _make_session(None, None)
    response = _post(TestClient(app), uuid.uuid4(), None, rfq_file=("rfq.md", _RFQ_MD))
    assert response.status_code == 404
    assert llm.calls == []
