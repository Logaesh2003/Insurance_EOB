"""PostgreSQL-backed sliding-window rate limiter with advisory-safe cleanup."""

import math
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import RateLimitExceededError
from app.db.models import RateLimitEvent


async def enforce_rate_limit(
    session: AsyncSession,
    bucket_key: str,
    limit: int,
    window_seconds: int = 60,
) -> None:
    """Enforce a sliding-window rate limit backed by PostgreSQL."""
    now = datetime.now(UTC)
    window_start = now - timedelta(seconds=window_seconds)

    # Purge expired entries for this bucket
    await session.execute(
        delete(RateLimitEvent).where(
            RateLimitEvent.bucket_key == bucket_key,
            RateLimitEvent.created_at < window_start,
        )
    )

    result = await session.execute(
        select(func.count(RateLimitEvent.id), func.min(RateLimitEvent.created_at)).where(
            RateLimitEvent.bucket_key == bucket_key,
            RateLimitEvent.created_at >= window_start,
        )
    )
    count, oldest_ts = result.one()

    if count >= limit:
        retry_after = window_seconds
        if oldest_ts is not None:
            if oldest_ts.tzinfo is None:
                oldest_ts = oldest_ts.replace(tzinfo=UTC)
            elapsed = (now - oldest_ts).total_seconds()
            retry_after = max(1, math.ceil(window_seconds - elapsed))
        await session.commit()
        raise RateLimitExceededError(retry_after_seconds=retry_after)

    session.add(RateLimitEvent(bucket_key=bucket_key, created_at=now))
    await session.commit()
