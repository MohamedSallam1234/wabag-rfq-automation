"""Persist generated ``.xlsx`` outputs (RFQ Packages, Compliance Matrices) to storage + the DB.

Generated outputs are ordinary ``documents`` rows distinguished only by a runtime ``doc_type``
(not part of the classifier's :class:`~app.services.ingestion.classifier.DocType` enum). They are
never used as source material for later generations (see :data:`GENERATED_DOC_TYPES`).
"""

import logging
import re
import uuid

from sqlalchemy.ext.asyncio import AsyncSession
from storage3 import AsyncStorageClient
from storage3.utils import StorageException

from app.models.document import DocTypeSource, Document, RetentionPolicy
from app.services.ingestion.filetype import canonical_content_type
from app.services.ingestion.validation import plan_storage_path

logger = logging.getLogger(__name__)

#: ``doc_type`` stamped on generated RFQ datasheets.
RFQ_PACKAGE_DOC_TYPE = "RFQ Package"
#: ``doc_type`` stamped on generated technical compliance matrices.
COMPLIANCE_MATRIX_DOC_TYPE = "Compliance Matrix"
#: Every generated ``doc_type`` — excluded from RFQ-generation source context.
GENERATED_DOC_TYPES = (RFQ_PACKAGE_DOC_TYPE, COMPLIANCE_MATRIX_DOC_TYPE)

_XLSX_FALLBACK_MIME = "application/octet-stream"


class OutputStorageError(Exception):
    """The generated file could not be uploaded to storage."""


def slug(text: str, fallback: str = "equipment") -> str:
    """Slugify a name into a filesystem/key-safe stem (alphanumerics + underscores)."""
    return re.sub(r"[^A-Za-z0-9]+", "_", text).strip("_") or fallback


async def store_generated_xlsx(
    *,
    db: AsyncSession,
    storage: AsyncStorageClient,
    bucket: str,
    project_id: uuid.UUID,
    stem: str,
    data: bytes,
    doc_type: str,
) -> Document:
    """Upload ``data`` as ``{stem}.xlsx`` and persist it as a persistent ``documents`` row.

    The object is uploaded first; if the row then fails to persist, the uploaded object is removed
    (best effort) so storage and DB stay consistent, and the original exception propagates.

    Raises:
        OutputStorageError: The upload failed (nothing was persisted).
    """
    document_id = uuid.uuid4()
    xlsx_mime = canonical_content_type(".xlsx") or _XLSX_FALLBACK_MIME
    storage_path = plan_storage_path(project_id, document_id, stem, ".xlsx")
    try:
        await storage.from_(bucket).upload(storage_path, data, {"content-type": xlsx_mime})
    except StorageException as exc:
        logger.warning("failed to store generated output %s: %s", storage_path, exc)
        raise OutputStorageError(storage_path) from exc

    document = Document(
        id=document_id,
        project_id=project_id,
        original_filename=f"{stem}.xlsx",
        storage_bucket=bucket,
        storage_path=storage_path,
        content_type=xlsx_mime,
        size_bytes=len(data),
        page_count=None,
        sheet_names=None,
        doc_type=doc_type,
        doc_type_source=DocTypeSource.AUTO,
        retention=RetentionPolicy.PERSISTENT,
    )
    db.add(document)
    try:
        await db.flush()
        await db.refresh(document)
    except Exception:
        try:
            await storage.from_(bucket).remove([storage_path])
        except StorageException as cleanup_exc:
            logger.warning(
                "failed to remove orphaned output object %s/%s after persist failure: %s",
                bucket,
                storage_path,
                cleanup_exc,
            )
        raise
    return document
