"""Two-phase atomic micro-dollar AI budget ledger ($20.00 = 20_000_000 micros per user)."""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.core.exceptions import AIBudgetExceededError
from app.db.models import AIUsageLedger, User


@dataclass(frozen=True, slots=True)
class ReservationResult:
    ledger_id: uuid.UUID
    user_id: uuid.UUID
    estimated_cost_micros: int
    remaining_after_micros: int


class BudgetService:
    """Manages pre-flight micro-dollar reservations and post-call settlements/refunds."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def reserve(
        self,
        *,
        user_id: uuid.UUID,
        operation: str,
        model_name: str,
        estimated_cost_micros: int,
        document_id: uuid.UUID | None = None,
        correlation_id: str | None = None,
    ) -> ReservationResult:
        """Lock user row, verify budget ceiling, reserve micros, and release lock before I/O."""
        settings = get_settings()
        cap_micros = settings.max_ai_budget_micros
        estimate = max(1, int(estimated_cost_micros))

        async with self._session_factory() as session, session.begin():
            # Atomic conditional UPDATE ensures race-free enforcement across both Postgres and SQLite
            upd_res = await session.execute(
                update(User)
                .where(
                    User.id == user_id,
                    (User.ai_spent_micros + User.ai_reserved_micros + estimate) <= cap_micros,
                )
                .values(ai_reserved_micros=User.ai_reserved_micros + estimate)
                .returning(User.ai_spent_micros, User.ai_reserved_micros)
            )
            row = upd_res.first()
            if row is None:
                user_res = await session.execute(
                    select(User).where(User.id == user_id).with_for_update()
                )
                user = user_res.scalar_one()
                total_committed = user.ai_spent_micros + user.ai_reserved_micros
                remaining = max(0, cap_micros - total_committed)
                raise AIBudgetExceededError(
                    remaining_micros=remaining,
                    cap_micros=cap_micros,
                )

            spent_now, reserved_now = row
            ledger = AIUsageLedger(
                user_id=user_id,
                document_id=document_id,
                operation=operation,
                model_name=model_name,
                status="RESERVED",
                estimated_cost_micros=estimate,
                correlation_id=correlation_id,
            )
            session.add(ledger)
            await session.flush()
            ledger_id = ledger.id
            remaining_after = max(0, cap_micros - (spent_now + reserved_now))

        return ReservationResult(
            ledger_id=ledger_id,
            user_id=user_id,
            estimated_cost_micros=estimate,
            remaining_after_micros=remaining_after,
        )

    async def settle(
        self,
        *,
        ledger_id: uuid.UUID,
        actual_cost_micros: int,
        prompt_tokens: int = 0,
        cached_tokens: int = 0,
        completion_tokens: int = 0,
        pages_processed: int = 0,
    ) -> None:
        """Atomically settle reserved micros into spent micros using exact usage counts."""
        actual = max(0, int(actual_cost_micros))
        async with self._session_factory() as session, session.begin():
            ledger_res = await session.execute(
                select(AIUsageLedger).where(AIUsageLedger.id == ledger_id).with_for_update()
            )
            ledger = ledger_res.scalar_one()
            if ledger.status != "RESERVED":
                return

            user_res = await session.execute(
                select(User).where(User.id == ledger.user_id).with_for_update()
            )
            user = user_res.scalar_one()

            user.ai_reserved_micros = max(0, user.ai_reserved_micros - ledger.estimated_cost_micros)
            user.ai_spent_micros += actual

            ledger.status = "SETTLED"
            ledger.actual_cost_micros = actual
            ledger.prompt_tokens = max(0, prompt_tokens)
            ledger.cached_tokens = max(0, cached_tokens)
            ledger.completion_tokens = max(0, completion_tokens)
            ledger.pages_processed = max(0, pages_processed)
            ledger.settled_at = datetime.now(UTC)

    async def refund(self, *, ledger_id: uuid.UUID) -> None:
        """Refund a pending reservation if the upstream Azure AI call fails or is cancelled."""
        async with self._session_factory() as session, session.begin():
            ledger_res = await session.execute(
                select(AIUsageLedger).where(AIUsageLedger.id == ledger_id).with_for_update()
            )
            ledger = ledger_res.scalar_one()
            if ledger.status != "RESERVED":
                return

            user_res = await session.execute(
                select(User).where(User.id == ledger.user_id).with_for_update()
            )
            user = user_res.scalar_one()

            user.ai_reserved_micros = max(0, user.ai_reserved_micros - ledger.estimated_cost_micros)
            ledger.status = "REFUNDED"
            ledger.actual_cost_micros = 0
            ledger.settled_at = datetime.now(UTC)
