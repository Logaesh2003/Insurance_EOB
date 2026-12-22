"""Document initiation, direct-to-blob confirmation, CRUD, citation lookup, and SSE progress."""

import asyncio
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta

import orjson
from fastapi import APIRouter, Depends, Header, Query, Response
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.api.v1.deps import (
    get_current_user,
    rate_limit_upload,
    to_document_detail,
    to_document_summary,
)
from app.core.config import get_settings
from app.core.exceptions import (
    AppError,
    DocumentQuotaExceededError,
    IdempotencyConflictError,
    NotFoundError,
    ServiceConfigurationError,
    ValidationAppError,
)
from app.core.logging import new_correlation_id
from app.core.security import canonical_request_hash
from app.db.models import Document, DocumentChunk, IdempotencyKey, User
from app.db.session import get_db, get_session_factory
from app.schemas.documents import (
    ChunkCitationSnippet,
    ConfirmUploadResponse,
    DocumentDetailResponse,
    DocumentSummaryResponse,
    InitiateUploadRequest,
    InitiateUploadResponse,
)
from app.services.blob_service import BlobStorageService, sanitize_filename, validate_pdf_bytes
from app.services.queue_service import QueueService

router = APIRouter(prefix="/documents", tags=["documents"])

TERMINAL_STATUSES = frozenset({"READY", "FAILED", "EXPIRED"})
ACTIVE_QUEUED_OR_DONE_STATUSES = frozenset(
    {"UPLOADED", "QUEUED", "EXTRACTING", "ANALYZING", "INDEXING", "READY"}
)


def get_blob_service() -> BlobStorageService:
    return BlobStorageService()


def get_queue_service() -> QueueService:
    return QueueService()


@router.post("/initiate", response_model=InitiateUploadResponse, status_code=201)
async def initiate_upload(
    payload: InitiateUploadRequest,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    current_user: User = Depends(rate_limit_upload),
    db: AsyncSession = Depends(get_db),
    blob_service: BlobStorageService = Depends(get_blob_service),
) -> InitiateUploadResponse | JSONResponse:
    if not idempotency_key:
        raise ValidationAppError(
            "Idempotency-Key header (UUIDv4) is required.",
            error_code="MISSING_IDEMPOTENCY_KEY",
        )
    try:
        parsed_key = uuid.UUID(idempotency_key, version=4)
        key_str = str(parsed_key)
    except ValueError as exc:
        raise ValidationAppError(
            "Idempotency-Key header must be a valid UUIDv4.",
            error_code="INVALID_IDEMPOTENCY_KEY",
        ) from exc

    settings = get_settings()
    if settings.environment != "test":
        missing = settings.missing_azure_ai_settings()
        if missing:
            raise ServiceConfigurationError(
                "Azure AI services are not configured yet. Set valid values in .env and restart: "
                + ", ".join(missing)
            )
    if payload.file_size_bytes > settings.max_file_size_bytes:
        raise ValidationAppError(
            f"PDF size exceeds maximum allowed {settings.max_file_size_bytes // (1024 * 1024)} MB.",
            error_code="FILE_TOO_LARGE",
        )

    endpoint_name = "/api/v1/documents/initiate"
    req_hash = canonical_request_hash(payload.model_dump())
    now = datetime.now(UTC)

    # 1. Check idempotency record
    idem_res = await db.execute(
        select(IdempotencyKey).where(
            IdempotencyKey.user_id == current_user.id,
            IdempotencyKey.endpoint == endpoint_name,
            IdempotencyKey.idempotency_key == key_str,
        )
    )
    existing_idem = idem_res.scalar_one_or_none()
    if existing_idem is not None:
        exp = existing_idem.expires_at
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=UTC)
        if exp > now:
            if existing_idem.request_hash != req_hash:
                raise IdempotencyConflictError()
            return JSONResponse(
                status_code=existing_idem.response_status,
                content=existing_idem.response_body,
            )
        # Expired key can be replaced
        await db.delete(existing_idem)
        await db.flush()

    # 2. Check SHA-256 content deduplication for active documents
    dup_res = await db.execute(
        select(Document).where(
            Document.user_id == current_user.id,
            Document.sha256_hash == payload.sha256_hash,
            Document.status.notin_(["FAILED", "EXPIRED"]),
        )
    )
    existing_doc = dup_res.scalar_one_or_none()
    if existing_doc is not None:
        upload_url: str | None = None
        upload_headers: dict[str, str] = {}
        expires_at: datetime | None = None
        if existing_doc.status == "INITIATED":
            upload_url, expires_at = blob_service.generate_write_sas_url(existing_doc.blob_name)
            upload_headers = {
                "x-ms-blob-type": "BlockBlob",
                "Content-Type": "application/pdf",
            }
        resp_obj = InitiateUploadResponse(
            document=to_document_summary(existing_doc),
            upload_url=upload_url,
            upload_headers=upload_headers,
            deduplicated=True,
            expires_at=expires_at,
        )
        serialized = orjson.loads(resp_obj.model_dump_json())
        db.add(
            IdempotencyKey(
                user_id=current_user.id,
                endpoint=endpoint_name,
                idempotency_key=key_str,
                request_hash=req_hash,
                response_status=200,
                response_body=serialized,
                expires_at=now + timedelta(hours=settings.idempotency_ttl_hours),
            )
        )
        await db.commit()
        return JSONResponse(status_code=200, content=serialized)

    # 3. Atomically reserve upload quota slot (row lock + conditional update)
    quota_res = await db.execute(
        update(User)
        .where(
            User.id == current_user.id,
            User.documents_quota_used < settings.max_documents_per_user,
        )
        .values(documents_quota_used=User.documents_quota_used + 1)
        .returning(User.documents_quota_used)
    )
    if quota_res.first() is None:
        user_res = await db.execute(
            select(User).where(User.id == current_user.id).with_for_update()
        )
        locked_user = user_res.scalar_one()
        raise DocumentQuotaExceededError(
            used=locked_user.documents_quota_used,
            limit=settings.max_documents_per_user,
        )
    doc_id = uuid.uuid4()
    safe_name = sanitize_filename(payload.filename)
    blob_name = f"{current_user.id}/{doc_id}/{safe_name}"

    doc = Document(
        id=doc_id,
        user_id=current_user.id,
        filename=payload.filename,
        sha256_hash=payload.sha256_hash,
        file_size_bytes=payload.file_size_bytes,
        blob_name=blob_name,
        status="INITIATED",
        correlation_id=new_correlation_id(),
    )
    db.add(doc)
    await db.flush()

    upload_url, expires_at = blob_service.generate_write_sas_url(blob_name)
    resp_obj = InitiateUploadResponse(
        document=to_document_summary(doc),
        upload_url=upload_url,
        upload_headers={
            "x-ms-blob-type": "BlockBlob",
            "Content-Type": "application/pdf",
        },
        deduplicated=False,
        expires_at=expires_at,
    )
    serialized = orjson.loads(resp_obj.model_dump_json())

    db.add(
        IdempotencyKey(
            user_id=current_user.id,
            endpoint=endpoint_name,
            idempotency_key=key_str,
            request_hash=req_hash,
            response_status=201,
            response_body=serialized,
            expires_at=now + timedelta(hours=settings.idempotency_ttl_hours),
        )
    )
    await db.commit()
    return JSONResponse(status_code=201, content=serialized)


@router.post("/{doc_id}/confirm", response_model=ConfirmUploadResponse)
async def confirm_upload(
    doc_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    blob_service: BlobStorageService = Depends(get_blob_service),
    queue_service: QueueService = Depends(get_queue_service),
) -> ConfirmUploadResponse:
    res = await db.execute(
        select(Document)
        .where(Document.id == doc_id, Document.user_id == current_user.id)
        .with_for_update()
    )
    doc = res.scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.")

    if doc.status in ACTIVE_QUEUED_OR_DONE_STATUSES:
        return ConfirmUploadResponse(
            document=to_document_summary(doc),
            queued=False,
            correlation_id=doc.correlation_id,
        )

    if doc.status in ("FAILED", "EXPIRED"):
        raise ValidationAppError(
            f"Document upload is {doc.status.lower()} and cannot be confirmed.",
            error_code="INVALID_DOCUMENT_STATE",
        )

    settings = get_settings()
    blob_bytes, etag = await blob_service.download_blob(doc.blob_name)
    try:
        page_count = validate_pdf_bytes(
            blob_bytes,
            max_size_bytes=settings.max_file_size_bytes,
            max_pages=settings.max_pdf_pages,
        )
    except ValidationAppError as exc:
        doc.status = "FAILED"
        doc.error_message = exc.message
        doc.version += 1
        await db.commit()
        raise

    correlation_id = doc.correlation_id or new_correlation_id()
    doc.page_count = page_count
    doc.etag = etag
    doc.correlation_id = correlation_id
    doc.status = "UPLOADED"
    doc.version += 1
    await db.flush()

    doc.status = "QUEUED"
    doc.version += 1
    await db.commit()

    try:
        await queue_service.enqueue_processing_job(
            document_id=str(doc.id),
            user_id=str(doc.user_id),
            blob_name=doc.blob_name,
            etag=doc.etag,
            correlation_id=correlation_id,
        )
    except Exception as exc:
        doc.status = "INITIATED"
        doc.version += 1
        await db.commit()
        raise AppError(
            status_code=503,
            error_code="QUEUE_ENQUEUE_FAILED",
            message="Storage queue is temporarily unavailable. Please retry confirming upload.",
        ) from exc

    return ConfirmUploadResponse(
        document=to_document_summary(doc),
        queued=True,
        correlation_id=correlation_id,
    )


@router.get("", response_model=list[DocumentSummaryResponse])
async def list_documents(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[DocumentSummaryResponse]:
    res = await db.execute(
        select(Document)
        .where(Document.user_id == current_user.id)
        .order_by(Document.created_at.desc())
    )
    return [to_document_summary(d) for d in res.scalars().all()]


@router.get("/{doc_id}", response_model=DocumentDetailResponse)
async def get_document(
    doc_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> DocumentDetailResponse:
    res = await db.execute(
        select(Document)
        .options(selectinload(Document.line_items))
        .where(Document.id == doc_id, Document.user_id == current_user.id)
    )
    doc = res.scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.")
    return to_document_detail(doc)


@router.get("/{doc_id}/chunks", response_model=list[ChunkCitationSnippet])
async def get_document_chunks_by_page(
    doc_id: uuid.UUID,
    page: int = Query(default=1, ge=1, le=40),
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[ChunkCitationSnippet]:
    doc_exists = await db.execute(
        select(Document.id).where(Document.id == doc_id, Document.user_id == current_user.id)
    )
    if doc_exists.scalar_one_or_none() is None:
        raise NotFoundError("Document not found.")

    res = await db.execute(
        select(DocumentChunk)
        .where(
            DocumentChunk.document_id == doc_id,
            DocumentChunk.user_id == current_user.id,
            DocumentChunk.page_number == page,
        )
        .order_by(DocumentChunk.chunk_index.asc())
    )
    return [
        ChunkCitationSnippet(
            page_number=c.page_number,
            section_title=c.section_title,
            content=c.content,
        )
        for c in res.scalars().all()
    ]


@router.delete("/{doc_id}", status_code=204)
async def delete_document(
    doc_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    blob_service: BlobStorageService = Depends(get_blob_service),
) -> Response:
    res = await db.execute(
        select(Document).where(Document.id == doc_id, Document.user_id == current_user.id)
    )
    doc = res.scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.")

    blob_name = doc.blob_name
    # User-initiated deletion does NOT reset the 3-document upload quota cap
    await db.delete(doc)
    await db.commit()

    await blob_service.delete_blob(blob_name)
    return Response(status_code=204)


@router.get("/{doc_id}/events")
async def stream_document_events(
    doc_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    res = await db.execute(
        select(Document).where(Document.id == doc_id, Document.user_id == current_user.id)
    )
    doc = res.scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.")

    session_factory = get_session_factory()
    user_id = current_user.id
    await db.rollback()

    async def event_generator() -> AsyncGenerator[str, None]:
        last_version = -1
        heartbeat_counter = 0

        while True:
            async with session_factory() as session:
                doc_res = await session.execute(
                    select(Document).where(
                        Document.id == doc_id,
                        Document.user_id == user_id,
                    )
                )
                latest = doc_res.scalar_one_or_none()

            if latest is None:
                yield 'event: error\ndata: {"error_code": "NOT_FOUND"}\n\n'
                return

            if latest.version != last_version:
                last_version = latest.version
                payload = {
                    "document_id": str(latest.id),
                    "status": latest.status,
                    "version": latest.version,
                    "page_count": latest.page_count,
                    "error_message": latest.error_message,
                }
                yield f"event: status\ndata: {orjson.dumps(payload).decode('utf-8')}\n\n"
                if latest.status in TERMINAL_STATUSES:
                    return

            await asyncio.sleep(0.8)
            heartbeat_counter += 1
            if heartbeat_counter >= 15:
                heartbeat_counter = 0
                yield ": ping\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
