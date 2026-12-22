"""Azure Event Grid webhook handler for BlobCreated events and subscription validation."""

import logging
from typing import Any

from fastapi import APIRouter, Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import ValidationAppError
from app.core.logging import new_correlation_id
from app.db.models import Document
from app.db.session import get_db
from app.services.blob_service import BlobStorageService, validate_pdf_bytes
from app.services.queue_service import QueueService, parse_queue_message_content

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/eventgrid")
async def handle_eventgrid(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    body = await request.json()
    events = body if isinstance(body, list) else [body]
    blob_service = BlobStorageService()
    queue_service = QueueService()
    settings = get_settings()

    processed = 0
    for event in events:
        event_type = event.get("eventType")
        if event_type == "Microsoft.EventGrid.SubscriptionValidationEvent":
            code = (event.get("data") or {}).get("validationCode")
            return {"validationResponse": code}

        if event_type == "Microsoft.Storage.BlobCreated":
            import orjson

            parsed = parse_queue_message_content(orjson.dumps(event).decode("utf-8"))
            if not parsed.blob_name:
                continue

            res = await db.execute(
                select(Document).where(Document.blob_name == parsed.blob_name).with_for_update()
            )
            doc = res.scalar_one_or_none()
            if doc is None or doc.status != "INITIATED":
                continue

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
                continue

            corr_id = doc.correlation_id or new_correlation_id()
            doc.page_count = page_count
            doc.etag = etag or parsed.etag
            doc.correlation_id = corr_id
            doc.status = "QUEUED"
            doc.version += 1
            await db.commit()

            await queue_service.enqueue_processing_job(
                document_id=str(doc.id),
                user_id=str(doc.user_id),
                blob_name=doc.blob_name,
                etag=doc.etag,
                correlation_id=corr_id,
            )
            processed += 1

    return {"processed": processed}
