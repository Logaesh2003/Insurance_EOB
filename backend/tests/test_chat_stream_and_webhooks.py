import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import update

from app.api.v1.chat import get_rag_service
from app.core.security import hash_password
from app.db.models import Document, DocumentChunk, User
from app.services.budget_service import BudgetService
from app.services.rag_service import RAGService
from app.workers.eob_worker import EOBWorkerProcessor
from tests.conftest import FakeBlobStorageService, FakeQueueService, make_valid_pdf_bytes


class _MockStreamDelta:
    def __init__(self, content: str | None) -> None:
        self.content = content


class _MockStreamChoice:
    def __init__(self, content: str | None) -> None:
        self.delta = _MockStreamDelta(content)


class _MockPromptDetails:
    def __init__(self, cached_tokens: int) -> None:
        self.cached_tokens = cached_tokens


class _MockUsage:
    def __init__(self, prompt: int, completion: int, cached: int) -> None:
        self.prompt_tokens = prompt
        self.completion_tokens = completion
        self.prompt_tokens_details = _MockPromptDetails(cached)


class _MockStreamChunk:
    def __init__(self, content: str | None, usage: _MockUsage | None = None) -> None:
        self.choices = [_MockStreamChoice(content)] if content is not None else []
        self.usage = usage


class _MockAsyncOpenAI:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return None

    @property
    def chat(self):
        return self

    @property
    def completions(self):
        return self

    async def create(self, **_kwargs):
        async def _gen():
            yield _MockStreamChunk("You owe ")
            yield _MockStreamChunk("$45.00 [Page 1].")
            yield _MockStreamChunk(None, usage=_MockUsage(prompt=300, completion=12, cached=100))

        return _gen()


@pytest.mark.asyncio
async def test_chat_stream_budget_enforcement_and_citation_persistence(
    client: AsyncClient, test_db
):
    reg = await client.post(
        "/api/v1/auth/register",
        json={"username": "chat_user", "password": "Password123!"},
    )
    token = reg.json()["access_token"]
    user_id = uuid.UUID(reg.json()["user"]["id"])
    doc_id = uuid.uuid4()

    async with test_db() as session, session.begin():
        session.add(
            Document(
                id=doc_id,
                user_id=user_id,
                filename="eob.pdf",
                sha256_hash="c" * 64,
                file_size_bytes=500,
                blob_name=f"{user_id}/{doc_id}/eob.pdf",
                status="READY",
                insurer_name="CareFirst",
                extracted_metrics={"patient_responsibility": 45.0},
            )
        )
        session.add(
            DocumentChunk(
                document_id=doc_id,
                user_id=user_id,
                chunk_index=0,
                page_number=1,
                section_title="Copay Summary",
                content="Copay applied on office visit: $45.00.",
                token_count=12,
                embedding=[1.0] + [0.0] * 1535,
                fts_vector="copay applied office visit 45",
            )
        )

    class TestRAG(RAGService):
        async def embed_texts(self, *, texts, **_kwargs):
            return [[1.0] + [0.0] * 1535 for _ in texts]

        def _build_client(self):
            return _MockAsyncOpenAI()  # type: ignore[return-value]

    client._transport.app.dependency_overrides[get_rag_service] = lambda: TestRAG(  # type: ignore[attr-defined]
        test_db, BudgetService(test_db)
    )

    headers = {"Authorization": f"Bearer {token}"}
    stream_res = await client.post(
        f"/api/v1/documents/{doc_id}/chat/stream",
        headers=headers,
        json={"question": "Why do I owe $45?"},
    )
    assert stream_res.status_code == 200
    body = stream_res.text
    assert "event: token" in body
    assert "event: done" in body
    assert "[Page 1]" in body
    profile = (await client.get("/api/v1/auth/me", headers=headers)).json()
    assert profile["quotas"]["ai_spent_micros"] == 110
    assert profile["quotas"]["ai_reserved_micros"] == 0
    assert profile["quotas"]["ai_remaining_micros"] == 20_000_000 - 110

    blank = await client.post(
        f"/api/v1/documents/{doc_id}/chat/stream",
        headers=headers, json={"question": "   "},
    )
    assert blank.status_code == 422

    # Verify history & structured citations persisted
    hist = await client.get(f"/api/v1/documents/{doc_id}/chat", headers=headers)
    assert hist.status_code == 200
    msgs = hist.json()["messages"]
    assert len(msgs) == 2
    assert msgs[1]["citations"][0]["page_number"] == 1
    assert msgs[1]["citations"][0]["section_title"] == "Copay Summary"

    # Exhaust budget to $20.00 -> next chat stream request returns HTTP 402 AI_BUDGET_EXCEEDED
    async with test_db() as session, session.begin():
        await session.execute(
            update(User).where(User.id == user_id).values(ai_spent_micros=20_000_000)
        )

    blocked = await client.post(
        f"/api/v1/documents/{doc_id}/chat/stream",
        headers=headers,
        json={"question": "Another question"},
    )
    assert blocked.status_code == 402
    assert blocked.json()["error_code"] == "AI_BUDGET_EXCEEDED"


@pytest.mark.asyncio
async def test_eventgrid_webhook_validation_and_expired_lease_recovery(
    client: AsyncClient,
    test_db,
    fake_blob: FakeBlobStorageService,
):
    # 1. Event Grid SubscriptionValidation handshake
    val_res = await client.post(
        "/api/v1/webhooks/eventgrid",
        json=[
            {
                "eventType": "Microsoft.EventGrid.SubscriptionValidationEvent",
                "data": {"validationCode": "VERIFY-12345"},
            }
        ],
    )
    assert val_res.status_code == 200
    assert val_res.json() == {"validationResponse": "VERIFY-12345"}

    # 2. Expired lease takeover via atomic CAS
    user_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    blob_name = f"{user_id}/{doc_id}/stale_lease.pdf"
    pdf_bytes = make_valid_pdf_bytes(1)
    fake_blob.put_blob_sync(blob_name, pdf_bytes)

    async with test_db() as session, session.begin():
        session.add(
            User(id=user_id, username="lease_user", password_hash=hash_password("Password123!"))
        )
        session.add(
            Document(
                id=doc_id,
                user_id=user_id,
                filename="stale_lease.pdf",
                sha256_hash="d" * 64,
                file_size_bytes=len(pdf_bytes),
                blob_name=blob_name,
                status="ANALYZING",
                worker_id="dead-worker",
                lease_expires_at=datetime.now(UTC) - timedelta(minutes=10),
            )
        )

    worker = EOBWorkerProcessor(
        session_factory=test_db,
        blob_service=fake_blob,
        queue_service=FakeQueueService(),  # type: ignore[arg-type]
        doc_intel_service=None,  # type: ignore[arg-type]
        analyzer_service=None,  # type: ignore[arg-type]
        rag_service=None,  # type: ignore[arg-type]
        worker_id="recovery-worker",
    )
    claimed = await worker.claim_document_cas(doc_id)
    assert claimed is not None
    assert claimed.worker_id == "recovery-worker"
    assert claimed.status == "EXTRACTING"
