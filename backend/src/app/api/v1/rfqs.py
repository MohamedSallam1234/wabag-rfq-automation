"""Generate a populated RFQ datasheet for one equipment from a project's documents (open)."""

import asyncio
import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from storage3 import AsyncStorageClient
from storage3.utils import StorageException

from app.agents.llm.router import LLMFatalError, LLMRouter, LLMTransientError
from app.api.deps import get_db, get_router, get_storage, load_project_or_404
from app.core.config import Settings, get_settings
from app.models.document import Document
from app.schemas.document import DocumentRead
from app.schemas.rfq import RFQGenerationResponse
from app.services.ingestion.filetype import normalize_extension
from app.services.ingestion.validation import UploadValidationError, validate_upload_bytes
from app.services.outputs import (
    GENERATED_DOC_TYPES,
    RFQ_PACKAGE_DOC_TYPE,
    OutputStorageError,
    slug,
    store_generated_xlsx,
)
from app.services.rfq.generator import (
    RFQGenerationError,
    SourceDoc,
    generate_rfq,
    summarize,
)
from app.services.rfq.precedence import precedence_tier

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["rfqs"])

DbSession = Annotated[AsyncSession, Depends(get_db)]
Storage = Annotated[AsyncStorageClient, Depends(get_storage)]
AppSettings = Annotated[Settings, Depends(get_settings)]
Llm = Annotated[LLMRouter, Depends(get_router)]

#: ``doc_type`` stamped on generated RFQ outputs (kept as an alias for existing imports).
GENERATED_DOC_TYPE = RFQ_PACKAGE_DOC_TYPE


def _doc_label(filename: str, doc_type: str | None) -> str:
    """Human label for a source document (filename + classification)."""
    return f"{filename} ({doc_type or 'unclassified'})"


class SourceDecodeError(Exception):
    """Raised when a stored source document is not valid UTF-8 Markdown."""


async def _download_source(
    doc: Document, *, storage: AsyncStorageClient, bucket: str, sem: asyncio.Semaphore
) -> SourceDoc:
    """Resolve a stored project document into a :class:`SourceDoc` (download + decode Markdown)."""
    async with sem:
        raw = await storage.from_(bucket).download(doc.storage_path)
    try:
        markdown = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SourceDecodeError(f"Document {doc.storage_path} is not UTF-8 Markdown") from exc
    return SourceDoc(
        label=_doc_label(doc.original_filename, doc.doc_type),
        tier=precedence_tier(doc.doc_type),
        markdown=markdown,
    )


@router.post(
    "/projects/{project_id}/rfqs",
    status_code=status.HTTP_201_CREATED,
    response_model=RFQGenerationResponse,
)
async def generate_project_rfq(
    project_id: uuid.UUID,
    db: DbSession,
    storage: Storage,
    settings: AppSettings,
    llm: Llm,
    file: Annotated[UploadFile, File()],
    equipment: Annotated[str, Form(min_length=1)],
) -> RFQGenerationResponse:
    """Generate an RFQ datasheet for ``equipment`` from the project's documents(multiple LLM calls).

    The client POSTs the RFQ template (multipart ``file``) plus the ``equipment`` name. The template
    is validated and converted to Markdown in-memory (never stored); every project source document's
    stored Markdown is downloaded. Multiple LLM calls extract data per document and one final LLM
    call merges and fills the JSON result (map-reduce); the JSON result is rendered to a fresh
    ``.xlsx``, stored, and persisted as a ``documents`` row. Errors: 415 (bad template type),
    422 (unparseable template / no source documents / non-UTF-8 source content), 502 (LLM produced
    invalid JSON or a storage op failed), 503 (LLM unavailable), 404 (project missing).
    """
    project = await load_project_or_404(db, project_id)
    bucket = settings.SUPABASE_STORAGE_BUCKET

    # Convert the uploaded template to Markdown in-memory (reuse the intake pipeline); not stored.
    template_filename = file.filename or ""
    ext = normalize_extension(template_filename)
    if ext not in settings.ALLOWED_UPLOAD_EXTENSIONS:
        allowed = ", ".join(settings.ALLOWED_UPLOAD_EXTENSIONS)
        raise HTTPException(
            status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            f"Unsupported template type '{ext or template_filename}'; allowed: {allowed}",
        )
    try:
        validated = await validate_upload_bytes(file, ext=ext, settings=settings)
    except UploadValidationError as exc:
        raise HTTPException(exc.status_code, exc.detail) from exc
    template_md = validated.data.decode("utf-8")
    template_label = f"{template_filename} (RFQ Template)"

    # Source context = every project document except previously-generated RFQ outputs. Resolve each
    # stored document's Markdown concurrently.
    stmt = select(Document).where(
        Document.project_id == project_id,
        # Generated outputs (RFQ Packages, Compliance Matrices) are never source material.
        or_(Document.doc_type.is_(None), Document.doc_type.not_in(GENERATED_DOC_TYPES)),
    )
    db_documents = (await db.execute(stmt)).scalars().all()
    # Release the pooled DB connection before the multi-minute generation below: holding it
    # idle-in-transaction across the LLM calls lets Postgres/Supabase reap it, which then crashes
    # the final flush/rollback. The session transparently reacquires a fresh (pre-pinged) connection
    # for the INSERT; detached project/document rows stay readable (expire_on_commit=False).
    await db.close()
    sem = asyncio.Semaphore(settings.RFQ_MAX_CONCURRENT_EXTRACTIONS)
    try:
        sources = await asyncio.gather(
            *(
                _download_source(doc, storage=storage, bucket=bucket, sem=sem)
                for doc in db_documents
            )
        )
    except SourceDecodeError as exc:
        logger.warning("RFQ generation found non-markdown source content: %s", exc)
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "A project source document is not valid UTF-8 Markdown",
        ) from exc
    except StorageException as exc:
        logger.warning("RFQ generation could not read a source document: %s", exc)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "Could not read a source document"
        ) from exc

    if not sources:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "Project has no source documents to generate from",
        )

    try:
        generation, xlsx_bytes = await generate_rfq(
            equipment=equipment,
            template_label=template_label,
            template_md=template_md,
            sources=sources,
            llm=llm,
            max_concurrency=settings.RFQ_MAX_CONCURRENT_EXTRACTIONS,
        )
    except LLMTransientError as exc:
        logger.warning("RFQ generation LLM unavailable: %s", exc)
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "LLM is unavailable") from exc
    except LLMFatalError as exc:
        logger.warning("RFQ generation LLM fatal error: %s", exc)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "LLM rejected the request") from exc
    except RFQGenerationError as exc:
        logger.warning("RFQ generation produced unusable output: %s", exc)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "The model returned an invalid RFQ"
        ) from exc

    try:
        document = await store_generated_xlsx(
            db=db,
            storage=storage,
            bucket=bucket,
            project_id=project.id,
            stem=f"RFQ_{slug(equipment)}",
            data=xlsx_bytes,
            doc_type=GENERATED_DOC_TYPE,
        )
    except OutputStorageError as exc:
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "Could not store the generated RFQ"
        ) from exc
    return RFQGenerationResponse(
        document=DocumentRead.model_validate(document), summary=summarize(generation)
    )
