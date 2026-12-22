"""Standalone async EOB processing worker with CAS locking, semaphore concurrency, and poison queue."""

import asyncio
import contextlib
import logging
import os
import signal
import socket
import uuid
from datetime import UTC, datetime, timedelta

from azure.core.exceptions import HttpResponseError
from openai import APIStatusError
from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.exceptions import (
    AIBudgetExceededError,
    ServiceConfigurationError,
    ValidationAppError,
)
from app.core.logging import configure_logging
from app.db.models import Document, DocumentChunk, EOBLineItem, User
from app.db.session import get_session_factory
from app.services.blob_service import BlobStorageService, validate_pdf_bytes
from app.services.budget_service import BudgetService
from app.services.cleanup_service import expire_stale_initiated_uploads
from app.services.doc_intel_service import DocumentIntelligenceService, _is_dns_error
from app.services.eob_analyzer_service import EOBAnalyzerService
from app.services.queue_service import (
    ProcessingJobPayload,
    QueueService,
    parse_queue_message_content,
)
from app.services.rag_service import RAGService, chunk_eob_markdown

logger = logging.getLogger(__name__)


def make_worker_id() -> str:
    return f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:8]}"


class EOBWorkerProcessor:
    """Processes EOB queue jobs with exactly-once CAS semantics and bounded concurrency."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        blob_service: BlobStorageService,
        queue_service: QueueService,
        doc_intel_service: DocumentIntelligenceService,
        analyzer_service: EOBAnalyzerService,
        rag_service: RAGService,
        worker_id: str | None = None,
    ) -> None:
        self._settings = get_settings()
        self._session_factory = session_factory
        self._blob = blob_service
        self._queue = queue_service
        self._doc_intel = doc_intel_service
        self._analyzer = analyzer_service
        self._rag = rag_service
        self._worker_id = worker_id or make_worker_id()

    async def claim_document_cas(self, doc_id: uuid.UUID) -> Document | None:
        """Atomically claim a queued/uploaded or lease-expired document using compare-and-swap."""
        now = datetime.now(UTC)
        lease_until = now + timedelta(minutes=self._settings.worker_lease_minutes)

        async with self._session_factory() as session, session.begin():
            stmt = (
                update(Document)
                .where(
                    Document.id == doc_id,
                    (
                        Document.status.in_(["QUEUED", "UPLOADED"])
                        | (
                            Document.status.in_(["EXTRACTING", "ANALYZING", "INDEXING"])
                            & (Document.lease_expires_at < now)
                        )
                    ),
                )
                .values(
                    status="EXTRACTING",
                    worker_id=self._worker_id,
                    lease_expires_at=lease_until,
                    version=Document.version + 1,
                    updated_at=now,
                )
                .returning(Document)
            )
            result = await session.execute(stmt)
            return result.scalar_one_or_none()

    async def _transition_stage(self, doc_id: uuid.UUID, new_status: str) -> bool:
        now = datetime.now(UTC)
        lease_until = now + timedelta(minutes=self._settings.worker_lease_minutes)
        async with self._session_factory() as session, session.begin():
            res = await session.execute(
                update(Document)
                .where(Document.id == doc_id, Document.worker_id == self._worker_id)
                .values(
                    status=new_status,
                    lease_expires_at=lease_until,
                    version=Document.version + 1,
                    updated_at=now,
                )
                .returning(Document.id)
            )
            return res.scalar_one_or_none() is not None

    async def _mark_billable_extraction_done(self, doc_id: uuid.UUID, page_count: int) -> None:
        async with self._session_factory() as session, session.begin():
            await session.execute(
                update(Document)
                .where(Document.id == doc_id, Document.worker_id == self._worker_id)
                .values(
                    billable_extraction_completed=True,
                    page_count=page_count,
                    updated_at=datetime.now(UTC),
                )
            )

    async def _resolve_document_id(self, payload: ProcessingJobPayload) -> uuid.UUID | None:
        if payload.document_id:
            return uuid.UUID(payload.document_id)

        # Event Grid BlobCreated envelope: resolve by blob_name and validate if still INITIATED
        async with self._session_factory() as session, session.begin():
            res = await session.execute(
                select(Document).where(Document.blob_name == payload.blob_name).with_for_update()
            )
            doc = res.scalar_one_or_none()
            if doc is None:
                return None
            if doc.status == "INITIATED":
                blob_bytes, etag = await self._blob.download_blob(doc.blob_name)
                page_count = validate_pdf_bytes(
                    blob_bytes,
                    max_size_bytes=self._settings.max_file_size_bytes,
                    max_pages=self._settings.max_pdf_pages,
                )
                doc.page_count = page_count
                doc.etag = etag or payload.etag
                doc.status = "QUEUED"
                doc.version += 1
            return doc.id

    async def _mark_failed(
        self,
        *,
        doc_id: uuid.UUID,
        error_message: str,
        transient: bool,
    ) -> None:
        now = datetime.now(UTC)
        async with self._session_factory() as session, session.begin():
            doc_res = await session.execute(
                select(Document).where(
                    Document.id == doc_id, Document.worker_id == self._worker_id
                ).with_for_update()
            )
            doc = doc_res.scalar_one_or_none()
            if doc is None:
                return

            should_refund_slot = transient and not doc.billable_extraction_completed
            doc.status = "FAILED"
            doc.error_message = error_message[:500]
            doc.transient_failure = transient
            doc.worker_id = None
            doc.lease_expires_at = None
            doc.version += 1
            doc.updated_at = now

            if should_refund_slot:
                user_res = await session.execute(
                    select(User).where(User.id == doc.user_id).with_for_update()
                )
                user = user_res.scalar_one_or_none()
                if user is not None and user.documents_quota_used > 0:
                    user.documents_quota_used -= 1

    async def _release_lease_for_retry(self, doc_id: uuid.UUID) -> None:
        now = datetime.now(UTC)
        async with self._session_factory() as session, session.begin():
            await session.execute(
                update(Document)
                .where(Document.id == doc_id, Document.worker_id == self._worker_id)
                .values(
                    status="QUEUED",
                    worker_id=None,
                    lease_expires_at=None,
                    version=Document.version + 1,
                    updated_at=now,
                )
            )

    async def process_job(
        self,
        *,
        raw_content: str,
        dequeue_count: int,
    ) -> bool:
        """Process a single queue job. Returns True if queue message should be deleted."""
        payload = parse_queue_message_content(raw_content)
        doc_id = await self._resolve_document_id(payload)
        if doc_id is None:
            logger.warning("Ignoring queue message for unknown document blob=%s", payload.blob_name)
            return True

        claimed = await self.claim_document_cas(doc_id)
        if claimed is None:
            logger.info(
                "Skipping duplicate or already-claimed job",
                extra={"document_id": str(doc_id), "worker_id": self._worker_id},
            )
            return True

        correlation_id = claimed.correlation_id or payload.correlation_id
        user_id = claimed.user_id

        try:
            # Step 1: Download & verify PDF + Document Intelligence Layout Markdown
            pdf_bytes, _ = await self._blob.download_blob(claimed.blob_name)
            expected_pages = claimed.page_count or validate_pdf_bytes(
                pdf_bytes,
                max_size_bytes=self._settings.max_file_size_bytes,
                max_pages=self._settings.max_pdf_pages,
            )

            markdown, actual_pages = await self._doc_intel.extract_markdown(
                user_id=user_id,
                document_id=doc_id,
                pdf_bytes=pdf_bytes,
                expected_pages=expected_pages,
                correlation_id=correlation_id,
            )
            await self._mark_billable_extraction_done(doc_id, actual_pages)

            # Step 2: Structured EOB Metrics & Plain-English Benefits Synthesis
            if not await self._transition_stage(doc_id, "ANALYZING"):
                return True
            extraction = await self._analyzer.analyze_eob(
                user_id=user_id,
                document_id=doc_id,
                markdown=markdown,
                correlation_id=correlation_id,
            )

            # Step 3: Structure-Aware Markdown Chunking & Embedding
            if not await self._transition_stage(doc_id, "INDEXING"):
                return True
            chunks = chunk_eob_markdown(
                markdown, min_tokens=500, max_tokens=700, overlap_tokens=100
            )
            embeddings = await self._rag.embed_texts(
                user_id=user_id,
                document_id=doc_id,
                texts=[c.content for c in chunks],
                correlation_id=correlation_id,
            )

            # Step 4: Atomic single-transaction replacement of chunks, line items & READY state
            now = datetime.now(UTC)
            async with self._session_factory() as session, session.begin():
                dialect = session.bind.dialect.name if session.bind else "postgresql"

                owned = await session.scalar(
                    select(Document.id).where(
                        Document.id == doc_id, Document.worker_id == self._worker_id,
                        Document.status == "INDEXING",
                    ).with_for_update()
                )
                if owned is None:
                    return True

                await session.execute(
                    delete(DocumentChunk).where(DocumentChunk.document_id == doc_id)
                )
                await session.execute(delete(EOBLineItem).where(EOBLineItem.document_id == doc_id))

                for chunk, vec in zip(chunks, embeddings, strict=True):
                    fts_val = (
                        func.to_tsvector("english", chunk.content)
                        if dialect == "postgresql"
                        else chunk.content.lower()
                    )
                    session.add(
                        DocumentChunk(
                            document_id=doc_id,
                            user_id=user_id,
                            chunk_index=chunk.chunk_index,
                            page_number=chunk.page_number,
                            section_title=chunk.section_title,
                            content=chunk.content,
                            token_count=chunk.token_count,
                            embedding=vec,
                            fts_vector=fts_val,
                        )
                    )

                for item in extraction.line_items:
                    session.add(
                        EOBLineItem(
                            document_id=doc_id,
                            user_id=user_id,
                            line_number=item.line_number,
                            service_date=item.service_date,
                            cpt_code=item.cpt_code,
                            description=item.description[:500],
                            billed_amount=item.billed_amount,
                            allowed_amount=item.allowed_amount,
                            insurance_paid=item.insurance_paid,
                            deductible_amount=item.deductible_amount,
                            copay_amount=item.copay_amount,
                            coinsurance_amount=item.coinsurance_amount,
                            patient_responsibility=item.patient_responsibility,
                            status=item.status,
                            remark_code=item.remark_code,
                            remark_explanation=item.remark_explanation,
                            page_number=max(1, item.page_number),
                        )
                    )

                await session.execute(
                    update(Document)
                    .where(Document.id == doc_id, Document.worker_id == self._worker_id)
                    .values(
                        status="READY",
                        worker_id=None,
                        lease_expires_at=None,
                        error_message=None,
                        page_count=actual_pages,
                        raw_markdown=markdown,
                        insurer_name=extraction.insurer_name,
                        plan_name=extraction.plan_name,
                        claim_number=extraction.claim_number,
                        statement_date=extraction.statement_date,
                        service_date_range=extraction.service_date_range,
                        provider_name=extraction.provider_name,
                        network_status=extraction.network_status,
                        extracted_metrics=extraction.metrics.model_dump(),
                        benefits_summary=extraction.benefits_summary.model_dump(),
                        version=Document.version + 1,
                        updated_at=now,
                    )
                )

            logger.info(
                "EOB processing completed",
                extra={
                    "document_id": str(doc_id),
                    "user_id": str(user_id),
                    "correlation_id": correlation_id,
                    "worker_id": self._worker_id,
                },
            )
            return True

        except AIBudgetExceededError as exc:
            await self._mark_failed(doc_id=doc_id, error_message=exc.message, transient=False)
            await self._queue.send_to_poison_queue(raw_content, exc.message)
            return True
        except ValidationAppError as exc:
            await self._mark_failed(doc_id=doc_id, error_message=exc.message, transient=False)
            await self._queue.send_to_poison_queue(raw_content, exc.message)
            return True
        except ServiceConfigurationError as exc:
            logger.error(
                "Permanent configuration error processing document: %s",
                exc.message,
                extra={"document_id": str(doc_id), "user_id": str(user_id)},
            )
            # Release upload slot when billable extraction never ran due to missing config
            await self._mark_failed(doc_id=doc_id, error_message=exc.message, transient=True)
            await self._queue.send_to_poison_queue(raw_content, exc.error_code)
            return True
        except Exception as exc:
            # Fail fast on non-transient DNS or auth/deployment errors instead of retrying 20 min
            is_permanent_azure_err = _is_dns_error(exc) or (
                isinstance(exc, HttpResponseError) and exc.status_code in (401, 403, 404)
            ) or (
                isinstance(exc, APIStatusError) and exc.status_code in (401, 403, 404)
            )
            if is_permanent_azure_err:
                logger.error(
                    "Non-transient Azure service error processing document: %s",
                    exc,
                    extra={"document_id": str(doc_id), "user_id": str(user_id)},
                )
                status_code = getattr(exc, "status_code", None)
                if status_code == 404:
                    msg = (
                        "Azure AI resource or model deployment was not found (HTTP 404). "
                        "Verify AZURE_OPENAI_ENDPOINT and that both chat and embedding "
                        "deployments exist in Azure AI Foundry."
                    )
                else:
                    msg = (
                        "Unable to reach or authenticate with Azure AI services. "
                        "Verify AZURE_DOC_INTEL_* and AZURE_OPENAI_* values in .env and re-upload."
                    )
                await self._mark_failed(doc_id=doc_id, error_message=msg, transient=True)
                await self._queue.send_to_poison_queue(raw_content, type(exc).__name__)
                return True

            logger.exception(
                "Transient error processing document",
                extra={
                    "document_id": str(doc_id),
                    "user_id": str(user_id),
                    "correlation_id": correlation_id,
                },
            )
            if dequeue_count > self._settings.worker_max_dequeue_count:
                safe_msg = (
                    "We encountered a temporary platform issue processing this PDF after multiple "
                    "attempts. Your upload slot has been preserved if extraction did not complete."
                )
                await self._mark_failed(doc_id=doc_id, error_message=safe_msg, transient=True)
                await self._queue.send_to_poison_queue(raw_content, type(exc).__name__)
                return True

            # Release lease so next queue delivery can re-claim via CAS
            await self._release_lease_for_retry(doc_id)
            return False


async def run_worker() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)

    session_factory = get_session_factory()
    budget_service = BudgetService(session_factory)
    blob_service = BlobStorageService()
    queue_service = QueueService()
    processor = EOBWorkerProcessor(
        session_factory=session_factory,
        blob_service=blob_service,
        queue_service=queue_service,
        doc_intel_service=DocumentIntelligenceService(budget_service),
        analyzer_service=EOBAnalyzerService(budget_service),
        rag_service=RAGService(session_factory, budget_service),
    )

    await blob_service.ensure_container_and_cors()
    await queue_service.ensure_queues()

    semaphore = asyncio.Semaphore(settings.worker_concurrency)
    stop_event = asyncio.Event()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    async def handle_message(msg) -> None:
        async with semaphore:
            try:
                should_delete = await processor.process_job(
                    raw_content=msg.content,
                    dequeue_count=msg.dequeue_count or 1,
                )
                if should_delete:
                    await queue_service.delete_message(msg.id, msg.pop_receipt)
            except Exception:
                logger.exception("Unexpected error handling queue message id=%s", getattr(msg, "id", "?"))

    async def cleanup_loop() -> None:
        while not stop_event.is_set():
            try:
                expired = await expire_stale_initiated_uploads(session_factory, blob_service)
                if expired:
                    logger.info("Expired %d stale INITIATED uploads", expired)
            except Exception:
                logger.exception("Error during stale upload cleanup")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=settings.cleanup_interval_seconds)

    cleanup_task = asyncio.create_task(cleanup_loop())
    logger.info("ClarityEOB worker started", extra={"worker_id": processor._worker_id})

    try:
        while not stop_event.is_set():
            try:
                messages = await queue_service.receive_messages(
                    max_messages=settings.worker_concurrency,
                    visibility_timeout=settings.worker_lease_minutes * 60,
                )
            except Exception:
                logger.exception("Failed polling queue")
                messages = []

            if messages:
                await asyncio.gather(*(handle_message(m) for m in messages), return_exceptions=True)
            else:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(
                        stop_event.wait(), timeout=settings.worker_poll_interval_seconds
                    )
    finally:
        stop_event.set()
        cleanup_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await cleanup_task


if __name__ == "__main__":
    asyncio.run(run_worker())
