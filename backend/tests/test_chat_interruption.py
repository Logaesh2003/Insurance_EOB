import uuid

import pytest
from sqlalchemy import select

from app.db.models import AIUsageLedger, User
from app.services.budget_service import BudgetService
from app.services.rag_service import PreparedChatContext, RAGService
from tests.test_chat_stream_and_webhooks import _MockAsyncOpenAI


@pytest.mark.asyncio
async def test_disconnect_settles_generated_output_and_releases_reservation(test_db, monkeypatch):
    user_id = uuid.uuid4()
    async with test_db() as session, session.begin():
        session.add(User(id=user_id, username="interrupted", password_hash="unused"))
    budget = BudgetService(test_db)
    reservation = await budget.reserve(
        user_id=user_id, operation="rag_chat", model_name="gpt-4.1-mini",
        estimated_cost_micros=2000,
    )
    rag = RAGService(test_db, budget)
    monkeypatch.setattr(rag, "_build_client", lambda: _MockAsyncOpenAI())
    ctx = PreparedChatContext(
        user_id=user_id, document_id=uuid.uuid4(), question="Why?",
        deployment="gpt-4.1-mini", messages=[], retrieved_chunks=[],
        reservation=reservation, est_input_tokens=300, max_output_tokens=1200,
    )
    stream = rag.stream_prepared_chat(ctx)
    assert "event: token" in await anext(stream)
    await stream.aclose()
    async with test_db() as session:
        user = await session.get(User, user_id)
        ledger = await session.scalar(select(AIUsageLedger).where(AIUsageLedger.id == reservation.ledger_id))
        assert user.ai_reserved_micros == 0
        assert user.ai_spent_micros > 0
        assert ledger.status == "SETTLED"


@pytest.mark.asyncio
async def test_failure_before_output_refunds_reservation(test_db, monkeypatch):
    user_id = uuid.uuid4()
    async with test_db() as session, session.begin():
        session.add(User(id=user_id, username="failed_stream", password_hash="unused"))
    budget = BudgetService(test_db)
    reservation = await budget.reserve(user_id=user_id, operation="rag_chat", model_name="gpt-4.1-mini", estimated_cost_micros=2000)
    rag = RAGService(test_db, budget)

    def fail():
        raise RuntimeError("Upstream unavailable")

    monkeypatch.setattr(rag, "_build_client", fail)
    ctx = PreparedChatContext(user_id=user_id, document_id=uuid.uuid4(), question="Why?", deployment="gpt-4.1-mini", messages=[], retrieved_chunks=[], reservation=reservation, est_input_tokens=300, max_output_tokens=1200)
    assert "event: error" in "".join([event async for event in rag.stream_prepared_chat(ctx)])
    async with test_db() as session:
        user = await session.get(User, user_id)
        assert user.ai_reserved_micros == user.ai_spent_micros == 0
