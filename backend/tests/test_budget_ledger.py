import asyncio
import uuid

import pytest
from sqlalchemy import select

from app.core.exceptions import AIBudgetExceededError
from app.core.pricing import (
    calculate_doc_intel_cost_micros,
    calculate_llm_cost_micros,
    estimate_llm_cost_micros,
)
from app.core.security import hash_password
from app.db.models import AIUsageLedger, User
from app.services.budget_service import BudgetService


def test_micro_dollar_pricing_calculations():
    # gpt-4.1-mini: $0.40/1M input, $0.10/1M cached, $1.60/1M output
    est = estimate_llm_cost_micros("gpt-4.1-mini", 1_000_000, 1_000_000)
    assert est == 2_000_000  # $2.00

    actual = calculate_llm_cost_micros(
        "gpt-4.1-mini",
        prompt_tokens=1_000_000,
        cached_tokens=500_000,
        completion_tokens=250_000,
    )
    # 500k uncached ($0.20 = 200k) + 500k cached ($0.05 = 50k) + 250k output ($0.40 = 400k)
    assert actual == 650_000

    assert calculate_doc_intel_cost_micros(5) == 50_000


@pytest.mark.asyncio
async def test_two_phase_budget_reserve_settle_and_refund(test_db):
    user_id = uuid.uuid4()
    async with test_db() as session, session.begin():
        session.add(
            User(
                id=user_id,
                username="budget_user",
                password_hash=hash_password("Password123!"),
            )
        )

    budget = BudgetService(test_db)

    # 1. Reserve 500_000 micros ($0.50), then settle for 120_000 micros ($0.12)
    r1 = await budget.reserve(
        user_id=user_id,
        operation="eob_extraction",
        model_name="gpt-4.1-mini",
        estimated_cost_micros=500_000,
    )
    async with test_db() as session:
        u = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        assert u.ai_reserved_micros == 500_000
        assert u.ai_spent_micros == 0

    await budget.settle(
        ledger_id=r1.ledger_id,
        actual_cost_micros=120_000,
        prompt_tokens=1000,
        cached_tokens=200,
        completion_tokens=50,
    )
    async with test_db() as session:
        u = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        assert u.ai_reserved_micros == 0
        assert u.ai_spent_micros == 120_000
        ledger = (
            await session.execute(select(AIUsageLedger).where(AIUsageLedger.id == r1.ledger_id))
        ).scalar_one()
        assert ledger.status == "SETTLED"
        assert ledger.cached_tokens == 200

    # 2. Reserve 300_000 micros and refund on simulated upstream failure
    r2 = await budget.reserve(
        user_id=user_id,
        operation="rag_chat",
        model_name="gpt-4.1-mini",
        estimated_cost_micros=300_000,
    )
    await budget.refund(ledger_id=r2.ledger_id)
    async with test_db() as session:
        u = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        assert u.ai_reserved_micros == 0
        assert u.ai_spent_micros == 120_000
        ledger = (
            await session.execute(select(AIUsageLedger).where(AIUsageLedger.id == r2.ledger_id))
        ).scalar_one()
        assert ledger.status == "REFUNDED"


@pytest.mark.asyncio
async def test_budget_hard_ceiling_and_concurrent_reservations(test_db):
    user_id = uuid.uuid4()
    async with test_db() as session, session.begin():
        session.add(
            User(
                id=user_id,
                username="budget_cap_user",
                password_hash=hash_password("Password123!"),
                ai_spent_micros=15_000_000,  # $15.00 already spent; $5.00 left
            )
        )

    budget = BudgetService(test_db)

    # Fire 5 concurrent reservations of $2.00 (2_000_000 micros) each -> at most 2 can succeed ($4.00 <= $5.00)
    async def attempt():
        try:
            return await budget.reserve(
                user_id=user_id,
                operation="rag_chat",
                model_name="gpt-4.1-mini",
                estimated_cost_micros=2_000_000,
            )
        except AIBudgetExceededError as exc:
            return exc

    results = await asyncio.gather(*(attempt() for _ in range(5)))
    successes = [r for r in results if not isinstance(r, AIBudgetExceededError)]
    failures = [r for r in results if isinstance(r, AIBudgetExceededError)]

    assert len(successes) == 2
    assert len(failures) == 3
    assert failures[0].status_code == 402
    assert failures[0].error_code == "AI_BUDGET_EXCEEDED"

    async with test_db() as session:
        u = (await session.execute(select(User).where(User.id == user_id))).scalar_one()
        assert u.ai_spent_micros + u.ai_reserved_micros == 19_000_000
        assert u.ai_spent_micros + u.ai_reserved_micros <= 20_000_000
