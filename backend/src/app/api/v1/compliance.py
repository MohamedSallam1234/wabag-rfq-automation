"""Generate a Technical Compliance Matrix: one RFQ vs on-the-fly vendor offers (open).

The RFQ is either a generated RFQ Package of the project or an RFQ file uploaded with the request
(converted in memory like the offers, never stored).
"""

import asyncio
import logging
import time
import uuid
from pathlib import PurePosixPath
from typing import Annotated

import anyio
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy.ext.asyncio import AsyncSession
from storage3 import AsyncStorageClient
from storage3.utils import StorageException

from app.agents.llm.router import LLMFatalError, LLMRouter, LLMTransientError
from app.api.deps import (
    get_db,
    get_storage,
    get_tcm_router,
    load_document_or_404,
    load_project_or_404,
)
from app.core.config import Settings, get_settings
from app.models.project import Project
from app.schemas.compliance import ComplianceMatrixResponse
from app.schemas.document import DocumentRead
from app.services.compliance.evaluator import TcmParseError, evaluate_compliance, summarize
from app.services.compliance.ingest import (
    RfqConversionError,
    SourceFile,
    build_user_message,
    convert_offer,
    convert_rfq_xlsx,
    group_by_vendor,
)
from app.services.ingestion.validation import UploadValidationError
from app.services.outputs import (
    COMPLIANCE_MATRIX_DOC_TYPE,
    RFQ_PACKAGE_DOC_TYPE,
    OutputStorageError,
    slug,
    store_generated_xlsx,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["compliance"])

DbSession = Annotated[AsyncSession, Depends(get_db)]
Storage = Annotated[AsyncStorageClient, Depends(get_storage)]
AppSettings = Annotated[Settings, Depends(get_settings)]
TcmLlm = Annotated[LLMRouter, Depends(get_tcm_router)]

#: Vendor names go into ``<vendor name="…">`` in the prompt, so these characters are refused.
_FORBIDDEN_VENDOR_CHARS = frozenset('"<>')
_MAX_VENDOR_NAME_LENGTH = 100
#: Offers are converted in worker threads; bound how many run at once.
_MAX_CONCURRENT_CONVERSIONS = 4


def _validate_vendors(offer_vendors: list[str], n_files: int, settings: Settings) -> list[str]:
    """Check the per-file vendor names; return them stripped (same order as the files).

    Raises:
        HTTPException: 422 for a length mismatch, blank / overlong / unsafe names, names that
            differ only by case, or too many vendors / files.
    """
    if n_files == 0:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Upload at least one offer file")
    if len(offer_vendors) != n_files:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "offer_vendors must name the vendor of each offer file (same count and order)",
        )
    if n_files > settings.TCM_MAX_OFFER_FILES:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"At most {settings.TCM_MAX_OFFER_FILES} offer files per matrix",
        )
    names = [name.strip() for name in offer_vendors]
    by_folded: dict[str, str] = {}
    for name in names:
        if not name:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY, "Vendor names cannot be blank"
            )
        if len(name) > _MAX_VENDOR_NAME_LENGTH:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"Vendor names are limited to {_MAX_VENDOR_NAME_LENGTH} characters",
            )
        if _FORBIDDEN_VENDOR_CHARS.intersection(name):
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f'Vendor name {name!r} cannot contain the characters " < >',
            )
        previous = by_folded.setdefault(name.casefold(), name)
        if previous != name:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"Vendor names {previous!r} and {name!r} differ only by case",
            )
    if len(by_folded) > settings.TCM_MAX_VENDORS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"At most {settings.TCM_MAX_VENDORS} vendors per matrix",
        )
    return names


async def _convert_offers(files: list[UploadFile], *, settings: Settings) -> list[SourceFile]:
    """Convert every offer (bounded concurrency), preserving the upload order."""
    sem = asyncio.Semaphore(_MAX_CONCURRENT_CONVERSIONS)

    async def one(file: UploadFile) -> SourceFile:
        async with sem:
            return await convert_offer(file, settings=settings)

    try:
        return list(await asyncio.gather(*(one(file) for file in files)))
    except UploadValidationError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc


async def _rfq_from_package(
    db: AsyncSession,
    storage: AsyncStorageClient,
    project: Project,
    rfq_document_id: uuid.UUID,
) -> tuple[SourceFile, str]:
    """Load, download and convert a generated RFQ Package; return it with its filename."""
    rfq_doc = await load_document_or_404(db, rfq_document_id)
    if rfq_doc.project_id != project.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Document not found")
    if rfq_doc.doc_type != RFQ_PACKAGE_DOC_TYPE:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "The selected document is not a generated RFQ Package",
        )
    # Release the pooled DB connection before the long conversion + LLM call (see rfqs.py): an
    # idle-in-transaction connection would be reaped and crash the final INSERT.
    await db.close()

    try:
        rfq_bytes = await storage.from_(rfq_doc.storage_bucket).download(rfq_doc.storage_path)
    except StorageException as exc:
        logger.warning("compliance matrix could not read RFQ %s: %s", rfq_doc.storage_path, exc)
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, "Could not read the RFQ Package") from exc
    try:
        rfq = await anyio.to_thread.run_sync(convert_rfq_xlsx, rfq_doc.original_filename, rfq_bytes)
    except RfqConversionError as exc:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, str(exc)) from exc
    return rfq, rfq_doc.original_filename


async def _rfq_from_upload(
    db: AsyncSession, rfq_file: UploadFile, settings: Settings
) -> tuple[SourceFile, str]:
    """Convert an RFQ uploaded with the request (same formats as offers; never stored)."""
    await db.close()  # nothing else is read from the DB before the final INSERT
    try:
        rfq = await convert_offer(rfq_file, settings=settings, kind="RFQ")
    except UploadValidationError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    return rfq, rfq.name


@router.post(
    "/projects/{project_id}/compliance-matrices",
    status_code=status.HTTP_201_CREATED,
    response_model=ComplianceMatrixResponse,
)
async def generate_compliance_matrix(  # noqa: PLR0913, PLR0917
    project_id: uuid.UUID,
    db: DbSession,
    storage: Storage,
    settings: AppSettings,
    llm: TcmLlm,
    offer_files: Annotated[list[UploadFile], File()],
    offer_vendors: Annotated[list[str], Form()],
    rfq_document_id: Annotated[uuid.UUID | None, Form()] = None,
    rfq_file: Annotated[UploadFile | None, File()] = None,
    title: Annotated[str | None, Form(max_length=200)] = None,
) -> ComplianceMatrixResponse:
    """Evaluate vendor offers against one RFQ (a single LLM call).

    The RFQ is **exactly one** of ``rfq_document_id`` (a generated RFQ Package of this project) or
    ``rfq_file`` (an RFQ uploaded with the request: PDF, Word, Excel, Markdown or text). The client
    also POSTs every offer file as ``offer_files`` and, per file, its vendor in ``offer_vendors``
    (same order). Uploaded files — offers and RFQ — are converted to page-marked Markdown in memory
    and discarded, never stored or classified, and no other project document is read. The model's
    JSON matrix is validated, its coverage repaired where needed, rendered to ``.xlsx``, stored,
    and persisted as a ``documents`` row (``doc_type="Compliance Matrix"``). Errors: 404 (project
    / RFQ Package missing), 415 (offer or RFQ type), 413 (a file or the total input too large),
    422 (bad form, neither or both RFQ sources, not an RFQ Package, unparseable offer or RFQ), 502
    (invalid model JSON, storage failure), 503 (LLM unavailable), 400 (LLM refused).
    """
    started = time.monotonic()
    if (rfq_document_id is None) == (rfq_file is None):
        detail = "Choose a generated RFQ Package or upload an RFQ file"
        if rfq_file is not None:
            detail += ", not both"
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, detail)
    vendor_per_file = _validate_vendors(offer_vendors, len(offer_files), settings)
    project = await load_project_or_404(db, project_id)
    # The RFQ is converted before the offers so a bad RFQ fails fast.
    if rfq_file is not None:
        rfq, rfq_filename = await _rfq_from_upload(db, rfq_file, settings)
    elif rfq_document_id is not None:
        rfq, rfq_filename = await _rfq_from_package(db, storage, project, rfq_document_id)

    offers = await _convert_offers(offer_files, settings=settings)
    vendors = group_by_vendor(list(zip(vendor_per_file, offers, strict=True)))
    message = build_user_message(rfq, vendors, title=title)
    if len(message) > settings.TCM_MAX_INPUT_CHARS:
        raise HTTPException(
            status.HTTP_413_CONTENT_TOO_LARGE,
            f"The RFQ and offers are too large for one evaluation ({len(message):,} characters;"
            f" limit {settings.TCM_MAX_INPUT_CHARS:,}). Remove non-technical documents.",
        )
    logger.info(
        "compliance matrix: %d vendor(s), %d offer file(s), %d chars",
        len(vendors),
        len(offers),
        len(message),
    )

    try:
        matrix, report, xlsx_bytes = await evaluate_compliance(
            llm=llm, user_message=message, vendors=[v.name for v in vendors]
        )
    except LLMTransientError as exc:
        logger.warning("compliance matrix LLM unavailable: %s", exc)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "LLM is unavailable") from exc
    except LLMFatalError as exc:
        logger.warning("compliance matrix LLM fatal error: %s", exc)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "LLM rejected the request") from exc
    except TcmParseError as exc:
        logger.warning("compliance matrix produced unusable output: %s", exc)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "The model returned an invalid compliance matrix"
        ) from exc
    if not report.clean:
        logger.warning("compliance matrix coverage repaired: %s", report.summary())

    rfq_stem = slug(PurePosixPath(rfq_filename).stem, fallback="rfq")
    try:
        document = await store_generated_xlsx(
            db=db,
            storage=storage,
            bucket=settings.SUPABASE_STORAGE_BUCKET,
            project_id=project.id,
            stem=f"TCM_{rfq_stem}",
            data=xlsx_bytes,
            doc_type=COMPLIANCE_MATRIX_DOC_TYPE,
        )
    except OutputStorageError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "Could not store the compliance matrix"
        ) from exc
    logger.info(
        "compliance matrix %s stored (%d rows) in %.0fs",
        document.id,
        len(matrix.rows),
        time.monotonic() - started,
    )
    return ComplianceMatrixResponse(
        document=DocumentRead.model_validate(document), summary=summarize(matrix, report)
    )
