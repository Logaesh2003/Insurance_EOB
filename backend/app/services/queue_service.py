"""Azure Storage Queue wrapper supporting direct job payloads and Event Grid BlobCreated."""

import contextlib
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote, urlparse

import orjson
from azure.core.exceptions import ResourceExistsError
from azure.storage.queue.aio import QueueClient

from app.core.config import get_settings


@dataclass(frozen=True, slots=True)
class ProcessingJobPayload:
    document_id: str | None
    user_id: str | None
    blob_name: str
    etag: str | None
    correlation_id: str | None
    source: str = "direct"


def parse_queue_message_content(raw_content: str) -> ProcessingJobPayload:
    """Parse either our direct queue JSON payload or an Azure Event Grid BlobCreated envelope."""
    data: Any = json.loads(raw_content)

    # Event Grid CloudEvent or EventGridSchema wrapper (sometimes delivered as a single object or list)
    if isinstance(data, list) and data:
        data = data[0]

    if isinstance(data, dict) and data.get("eventType") == "Microsoft.Storage.BlobCreated":
        ev_data = data.get("data") or {}
        blob_url = ev_data.get("url", "")
        subject = data.get("subject", "")
        blob_name = ""
        marker = "/blobs/"
        if marker in subject:
            blob_name = unquote(subject.split(marker, 1)[1])
        elif blob_url:
            parsed = urlparse(blob_url)
            parts = [p for p in parsed.path.split("/") if p]
            # Strip container (and optional account in Azurite) prefix
            if len(parts) >= 2:
                blob_name = unquote("/".join(parts[1:]))
        return ProcessingJobPayload(
            document_id=None,
            user_id=None,
            blob_name=blob_name,
            etag=ev_data.get("eTag"),
            correlation_id=data.get("id"),
            source="event_grid",
        )

    return ProcessingJobPayload(
        document_id=data.get("document_id"),
        user_id=data.get("user_id"),
        blob_name=data["blob_name"],
        etag=data.get("etag"),
        correlation_id=data.get("correlation_id"),
        source="direct",
    )


class QueueService:
    """Async Azure Storage Queue service for eob-processing-queue and poison queue."""

    def __init__(self) -> None:
        self._settings = get_settings()

    def _queue_client(self, queue_name: str) -> QueueClient:
        return QueueClient.from_connection_string(
            self._settings.azure_storage_connection_string,
            queue_name=queue_name,
        )

    async def ensure_queues(self) -> None:
        for name in (
            self._settings.azure_storage_queue_name,
            self._settings.azure_storage_poison_queue_name,
        ):
            async with self._queue_client(name) as client:
                with contextlib.suppress(ResourceExistsError):
                    await client.create_queue()

    async def enqueue_processing_job(
        self,
        *,
        document_id: str,
        user_id: str,
        blob_name: str,
        etag: str | None,
        correlation_id: str,
    ) -> None:
        payload = orjson.dumps(
            {
                "document_id": document_id,
                "user_id": user_id,
                "blob_name": blob_name,
                "etag": etag,
                "correlation_id": correlation_id,
            }
        ).decode("utf-8")
        async with self._queue_client(self._settings.azure_storage_queue_name) as client:
            await client.send_message(payload)

    async def send_to_poison_queue(self, raw_content: str, error_reason: str) -> None:
        payload = orjson.dumps(
            {
                "original_message": raw_content,
                "error_reason": error_reason[:300],
            }
        ).decode("utf-8")
        async with self._queue_client(self._settings.azure_storage_poison_queue_name) as client:
            await client.send_message(payload)

    async def receive_messages(self, max_messages: int = 5, visibility_timeout: int = 300):
        async with self._queue_client(self._settings.azure_storage_queue_name) as client:
            pager = client.receive_messages(
                messages_per_page=max_messages,
                visibility_timeout=visibility_timeout,
            )
            # messages_per_page limits each request, not the entire async iterator.
            # Read one page so queued work does not lose visibility while waiting locally.
            async for page in pager.by_page():
                return [msg async for msg in page]
            return []

    async def delete_message(self, message_id: str, pop_receipt: str) -> None:
        async with self._queue_client(self._settings.azure_storage_queue_name) as client:
            await client.delete_message(message_id, pop_receipt)
