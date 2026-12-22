import uuid

import orjson
import pytest
from sqlalchemy import select

from app.core.exceptions import RateLimitExceededError
from app.core.rate_limiter import enforce_rate_limit
from app.core.security import hash_password
from app.db.models import Document, DocumentChunk, EOBLineItem, User
from app.schemas.eob import (
    BenefitsSummaryLLM,
    EOBExtractionLLM,
    EOBMetricsLLM,
    ExtractedLineItemLLM,
)
from app.services.budget_service import BudgetService
from app.services.eob_analyzer_service import reconcile_eob_extraction
from app.services.rag_service import RAGService, chunk_eob_markdown, compute_rrf_ranking
from app.workers.eob_worker import EOBWorkerProcessor
from tests.conftest import FakeBlobStorageService, FakeQueueService, make_valid_pdf_bytes


def test_structure_aware_markdown_chunker_preserves_tables_and_pages():
    table_block = "\n".join(
        [
            "| Date | CPT | Description | Billed | Paid | You Owe |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        + [
            f"| 2026-01-05 | 9921{i} | Office outpatient visit level {i} | $250.00 | $180.00 | $35.00 |"
            for i in range(12)
        ]
    )
    markdown = (
        "# Summary of Benefits\n\n"
        "Your claim was processed under your in-network PPO plan.\n\n"
        f"{table_block}\n\n"
        "<!-- PageBreak -->\n\n"
        "## Remark Code Explanations\n\n"
        "CO-45: Charge exceeds fee schedule or maximum allowable amount.\n"
    )

    chunks = chunk_eob_markdown(markdown, min_tokens=500, max_tokens=700, overlap_tokens=100)
    assert len(chunks) >= 2
    # Page 1 chunks retain the table intact without splitting mid-row
    page1_chunks = [c for c in chunks if c.page_number == 1]
    assert len(page1_chunks) >= 1
    assert any("99210" in c.content and "99219" in c.content for c in page1_chunks)

    page2_chunks = [c for c in chunks if c.page_number == 2]
    assert len(page2_chunks) == 1
    assert page2_chunks[0].section_title == "Remark Code Explanations"
    assert "CO-45" in page2_chunks[0].content


def test_rrf_ranking_and_numeric_discrepancy_reconciliation():
    id1, id2, id3, id4 = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    # id2 appears at rank 2 in vector and rank 1 in FTS -> highest combined RRF score
    ranked = compute_rrf_ranking([id1, id2, id3], [id2, id4, id1], k=60, top_n=3)
    assert ranked[0] == id2
    assert ranked[1] == id1

    parsed = EOBExtractionLLM(
        insurer_name="BlueCross Shield",
        plan_name="PPO Gold",
        claim_number="CLM-99881",
        statement_date="2026-02-01",
        service_date_range="2026-01-10",
        provider_name="Metro Clinic",
        network_status="IN_NETWORK",
        metrics=EOBMetricsLLM(
            total_billed=1000.0,
            network_discount=400.0,
            allowed_amount=600.0,
            insurance_paid=450.0,
            deductible_applied=100.0,
            copay_applied=0.0,
            coinsurance_applied=50.0,
            patient_responsibility=225.0,  # Discrepancy: 1000 - 400 - 450 = 150 != 225
            effective_coverage_pct=0.0,
            total_member_savings=0.0,
            deductible_ytd=500.0,
            deductible_limit=1500.0,
            oop_max_ytd=750.0,
            oop_max_limit=5000.0,
        ),
        benefits_summary=BenefitsSummaryLLM(
            plain_english_summary="Your visit was covered in network.",
            key_benefits_applied=[],
            why_you_owe_breakdown=[],
            alerts_and_action_items=[],
        ),
        line_items=[],
    )
    reconciled = reconcile_eob_extraction(parsed)
    assert reconciled.metrics.total_member_savings == 850.0
    assert reconciled.metrics.effective_coverage_pct == 85.0
    assert any(
        "discrepancy" in a.title.lower()
        for a in reconciled.benefits_summary.alerts_and_action_items
    )


@pytest.mark.asyncio
async def test_worker_cas_idempotency_lease_recovery_and_poison_queue(test_db):
    user_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    pdf_bytes = make_valid_pdf_bytes(1)
    blob_name = f"{user_id}/{doc_id}/sample.pdf"

    async with test_db() as session, session.begin():
        session.add(
            User(
                id=user_id,
                username="worker_user",
                password_hash=hash_password("Password123!"),
                documents_quota_used=1,
            )
        )
        session.add(
            Document(
                id=doc_id,
                user_id=user_id,
                filename="sample.pdf",
                sha256_hash="a" * 64,
                file_size_bytes=len(pdf_bytes),
                page_count=1,
                blob_name=blob_name,
                status="QUEUED",
            )
        )

    fake_blob = FakeBlobStorageService()
    fake_blob.put_blob_sync(blob_name, pdf_bytes)
    fake_queue = FakeQueueService()
    budget = BudgetService(test_db)

    class StubDocIntel:
        async def extract_markdown(self, **_kwargs):
            return "# Claim Overview\n\n| Service | Billed |\n| --- | --- |\n| Visit | $200.00 |", 1

    class StubAnalyzer:
        async def analyze_eob(self, **_kwargs):
            return EOBExtractionLLM(
                insurer_name="Acme Health",
                plan_name="Silver PPO",
                claim_number="C-101",
                statement_date="2026-02-01",
                service_date_range="2026-01-15",
                provider_name="Dr. Smith",
                network_status="IN_NETWORK",
                metrics=EOBMetricsLLM(
                    total_billed=200.0,
                    network_discount=50.0,
                    allowed_amount=150.0,
                    insurance_paid=120.0,
                    deductible_applied=0.0,
                    copay_applied=30.0,
                    coinsurance_applied=0.0,
                    patient_responsibility=30.0,
                    effective_coverage_pct=85.0,
                    total_member_savings=170.0,
                    deductible_ytd=None,
                    deductible_limit=None,
                    oop_max_ytd=None,
                    oop_max_limit=None,
                ),
                benefits_summary=BenefitsSummaryLLM(
                    plain_english_summary="Your office visit was covered in network with a $30 copay.",
                    key_benefits_applied=[],
                    why_you_owe_breakdown=[],
                    alerts_and_action_items=[],
                ),
                line_items=[
                    ExtractedLineItemLLM(
                        line_number=1,
                        service_date="2026-01-15",
                        cpt_code="99213",
                        description="Office visit",
                        billed_amount=200.0,
                        allowed_amount=150.0,
                        insurance_paid=120.0,
                        deductible_amount=0.0,
                        copay_amount=30.0,
                        coinsurance_amount=0.0,
                        patient_responsibility=30.0,
                        status="COVERED",
                        remark_code="N1",
                        remark_explanation="Standard copay applied.",
                        page_number=1,
                    )
                ],
            )

    class StubRAG(RAGService):
        async def embed_texts(self, *, texts, **_kwargs):
            return [[0.1] * 1536 for _ in texts]

    worker1 = EOBWorkerProcessor(
        session_factory=test_db,
        blob_service=fake_blob,
        queue_service=fake_queue,  # type: ignore[arg-type]
        doc_intel_service=StubDocIntel(),  # type: ignore[arg-type]
        analyzer_service=StubAnalyzer(),  # type: ignore[arg-type]
        rag_service=StubRAG(test_db, budget),
        worker_id="worker-1",
    )
    worker2 = EOBWorkerProcessor(
        session_factory=test_db,
        blob_service=fake_blob,
        queue_service=fake_queue,  # type: ignore[arg-type]
        doc_intel_service=StubDocIntel(),  # type: ignore[arg-type]
        analyzer_service=StubAnalyzer(),  # type: ignore[arg-type]
        rag_service=StubRAG(test_db, budget),
        worker_id="worker-2",
    )

    # Simulate worker-1 claiming and completing job
    payload_str = orjson.dumps(
        {
            "document_id": str(doc_id),
            "user_id": str(user_id),
            "blob_name": blob_name,
            "etag": "etag1",
            "correlation_id": "corr-1",
        }
    ).decode("utf-8")

    deleted1 = await worker1.process_job(raw_content=payload_str, dequeue_count=1)
    assert deleted1 is True

    # Duplicate delivery to worker-2 must be ignored cleanly via CAS and return True to delete message
    deleted2 = await worker2.process_job(raw_content=payload_str, dequeue_count=1)
    assert deleted2 is True

    async with test_db() as session:
        doc = (await session.execute(select(Document).where(Document.id == doc_id))).scalar_one()
        assert doc.status == "READY"
        assert doc.insurer_name == "Acme Health"
        chunks = (
            (
                await session.execute(
                    select(DocumentChunk).where(DocumentChunk.document_id == doc_id)
                )
            )
            .scalars()
            .all()
        )
        items = (
            (await session.execute(select(EOBLineItem).where(EOBLineItem.document_id == doc_id)))
            .scalars()
            .all()
        )
        assert len(chunks) == 1
        assert len(items) == 1

    # Test dead-lettering + quota refund on transient error before billable extraction
    doc2_id = uuid.uuid4()
    blob2 = f"{user_id}/{doc2_id}/fail.pdf"
    fake_blob.put_blob_sync(blob2, pdf_bytes)
    async with test_db() as session, session.begin():
        user = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        user.documents_quota_used = 2
        session.add(
            Document(
                id=doc2_id,
                user_id=user_id,
                filename="fail.pdf",
                sha256_hash="b" * 64,
                file_size_bytes=len(pdf_bytes),
                page_count=1,
                blob_name=blob2,
                status="QUEUED",
            )
        )

    class FailingDocIntel:
        async def extract_markdown(self, **_kwargs):
            raise RuntimeError("Transient 503 Azure outage")

    failing_worker = EOBWorkerProcessor(
        session_factory=test_db,
        blob_service=fake_blob,
        queue_service=fake_queue,  # type: ignore[arg-type]
        doc_intel_service=FailingDocIntel(),  # type: ignore[arg-type]
        analyzer_service=StubAnalyzer(),  # type: ignore[arg-type]
        rag_service=StubRAG(test_db, budget),
        worker_id="worker-fail",
    )
    payload2 = orjson.dumps(
        {
            "document_id": str(doc2_id),
            "user_id": str(user_id),
            "blob_name": blob2,
            "etag": "etag2",
            "correlation_id": "corr-2",
        }
    ).decode("utf-8")

    # Exceed max dequeue_count (> 3) -> moves to poison queue & releases unused upload slot
    should_del = await failing_worker.process_job(raw_content=payload2, dequeue_count=4)
    assert should_del is True
    assert len(fake_queue.poison) == 1
    async with test_db() as session:
        doc2 = (await session.execute(select(Document).where(Document.id == doc2_id))).scalar_one()
        user = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        assert doc2.status == "FAILED"
        assert doc2.transient_failure is True
        assert user.documents_quota_used == 1  # Slot released because extraction never completed!


@pytest.mark.asyncio
async def test_rag_chunk_isolation_and_rate_limiter(test_db):
    user_a = uuid.uuid4()
    user_b = uuid.uuid4()
    doc_a = uuid.uuid4()
    doc_b = uuid.uuid4()

    async with test_db() as session, session.begin():
        session.add_all(
            [
                User(id=user_a, username="rag_a", password_hash=hash_password("Password123!")),
                User(id=user_b, username="rag_b", password_hash=hash_password("Password123!")),
                Document(
                    id=doc_a,
                    user_id=user_a,
                    filename="a.pdf",
                    sha256_hash="1" * 64,
                    file_size_bytes=100,
                    blob_name=f"{user_a}/{doc_a}/a.pdf",
                    status="READY",
                ),
                Document(
                    id=doc_b,
                    user_id=user_b,
                    filename="b.pdf",
                    sha256_hash="2" * 64,
                    file_size_bytes=100,
                    blob_name=f"{user_b}/{doc_b}/b.pdf",
                    status="READY",
                ),
                DocumentChunk(
                    document_id=doc_a,
                    user_id=user_a,
                    chunk_index=0,
                    page_number=1,
                    section_title="Summary",
                    content="Alice paid $45 copay for cardiology consultation.",
                    token_count=10,
                    embedding=[1.0] + [0.0] * 1535,
                    fts_vector="alice paid copay cardiology",
                ),
                DocumentChunk(
                    document_id=doc_b,
                    user_id=user_b,
                    chunk_index=0,
                    page_number=1,
                    section_title="Secret",
                    content="Bob paid $999 for MRI scan.",
                    token_count=10,
                    embedding=[1.0] + [0.0] * 1535,
                    fts_vector="bob paid mri scan",
                ),
            ]
        )

    rag = RAGService(test_db, BudgetService(test_db))
    async with test_db() as session:
        # Querying Bob's document using Alice's user_id yields 0 chunks!
        leaked = await rag.hybrid_retrieve_chunks(
            session=session,
            user_id=user_a,
            document_id=doc_b,
            query_text="MRI scan",
            query_embedding=[1.0] + [0.0] * 1535,
        )
        assert leaked == []

        # Querying Alice's own document retrieves only Alice's chunk
        alice_chunks = await rag.hybrid_retrieve_chunks(
            session=session,
            user_id=user_a,
            document_id=doc_a,
            query_text="cardiology copay",
            query_embedding=[1.0] + [0.0] * 1535,
        )
        assert len(alice_chunks) == 1
        assert "Alice" in alice_chunks[0].content

        # Sliding-window rate limiter check
        for _ in range(3):
            await enforce_rate_limit(session, "test:bucket", limit=3, window_seconds=60)
        with pytest.raises(RateLimitExceededError) as exc_info:
            await enforce_rate_limit(session, "test:bucket", limit=3, window_seconds=60)
        assert exc_info.value.status_code == 429


@pytest.mark.asyncio
async def test_worker_fails_fast_on_missing_azure_config(test_db):
    from app.core.exceptions import ServiceConfigurationError

    user_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    pdf_bytes = make_valid_pdf_bytes(1)
    blob_name = f"{user_id}/{doc_id}/cfg_fail.pdf"
    fake_blob = FakeBlobStorageService()
    fake_blob.put_blob_sync(blob_name, pdf_bytes)
    fake_queue = FakeQueueService()

    async with test_db() as session, session.begin():
        session.add(
            User(
                id=user_id,
                username="cfg_user",
                password_hash=hash_password("Password123!"),
                documents_quota_used=1,
            )
        )
        session.add(
            Document(
                id=doc_id,
                user_id=user_id,
                filename="cfg_fail.pdf",
                sha256_hash="e" * 64,
                file_size_bytes=len(pdf_bytes),
                page_count=1,
                blob_name=blob_name,
                status="QUEUED",
            )
        )

    class UnconfiguredDocIntel:
        async def extract_markdown(self, **_kwargs):
            raise ServiceConfigurationError("Missing Azure Doc Intel config")

    worker = EOBWorkerProcessor(
        session_factory=test_db,
        blob_service=fake_blob,
        queue_service=fake_queue,  # type: ignore[arg-type]
        doc_intel_service=UnconfiguredDocIntel(),  # type: ignore[arg-type]
        analyzer_service=None,  # type: ignore[arg-type]
        rag_service=None,  # type: ignore[arg-type]
        worker_id="worker-cfg",
    )
    payload = orjson.dumps(
        {
            "document_id": str(doc_id),
            "user_id": str(user_id),
            "blob_name": blob_name,
            "etag": "e1",
            "correlation_id": "c1",
        }
    ).decode("utf-8")

    # Even on dequeue_count=1 it fails immediately, deletes queue message, and releases slot
    should_del = await worker.process_job(raw_content=payload, dequeue_count=1)
    assert should_del is True
    assert len(fake_queue.poison) == 1
    async with test_db() as session:
        doc = (await session.execute(select(Document).where(Document.id == doc_id))).scalar_one()
        user = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        assert doc.status == "FAILED"
        assert "Missing Azure Doc Intel config" in (doc.error_message or "")
        assert user.documents_quota_used == 0


def test_azure_openai_endpoint_normalization():
    from app.core.config import Settings

    for raw in (
        "https://my-res.openai.azure.com/",
        "https://my-res.openai.azure.com/openai/v1/",
        "https://my-res.services.ai.azure.com/openai/v1/responses",
        "https://my-res.openai.azure.com/openai/deployments/gpt-4.1-mini/chat/completions?api-version=2024-10-21",
    ):
        s = Settings(azure_openai_endpoint=raw, azure_openai_api_key="real-test-key")
        expected = (
            "https://my-res.services.ai.azure.com"
            if "services.ai" in raw
            else "https://my-res.openai.azure.com"
        )
        assert s.normalized_azure_openai_endpoint() == expected
        assert s.is_openai_configured() is True
