"""Periodic cleanup tasks: expire stale INITIATED uploads and purge old idempotency keys."""

import contextlib
from datetime import UTC, datetime, timedelta

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import get_settings
from app.db.models import Document, IdempotencyKey, User
from app.services.blob_service import BlobStorageService


async def expire_stale_initiated_uploads(
    session_factory: async_sessionmaker[AsyncSession],
    blob_service: BlobStorageService | None = None,
) -> int:
    """Mark INITIATED uploads older than TTL as EXPIRED and release their reserved upload slot."""
    settings = get_settings()
    cutoff = datetime.now(UTC) - timedelta(minutes=settings.initiated_upload_ttl_minutes)
    expired_blobs: list[str] = []

    async with session_factory() as session, session.begin():
        stale_res = await session.execute(
            select(Document)
            .where(Document.status == "INITIATED", Document.created_at < cutoff)
            .with_for_update()
        )
        stale_docs = list(stale_res.scalars().all())
        if not stale_docs:
            # Still purge expired idempotency keys opportunistically
            await session.execute(
                delete(IdempotencyKey).where(IdempotencyKey.expires_at < datetime.now(UTC))
            )
            return 0

        # Lock users in deterministic order to avoid deadlocks
        user_ids = sorted({doc.user_id for doc in stale_docs}, key=str)
        users_res = await session.execute(
            select(User).where(User.id.in_(user_ids)).with_for_update()
        )
        users_by_id = {u.id: u for u in users_res.scalars().all()}

        for doc in stale_docs:
            doc.status = "EXPIRED"
            doc.error_message = "Upload timed out before completion."
            doc.version += 1
            expired_blobs.append(doc.blob_name)
            user = users_by_id.get(doc.user_id)
            if user is not None and user.documents_quota_used > 0:
                user.documents_quota_used -= 1

        await session.execute(
            delete(IdempotencyKey).where(IdempotencyKey.expires_at < datetime.now(UTC))
        )

    if blob_service is not None:
        for blob_name in expired_blobs:
            with contextlib.suppress(Exception):
                await blob_service.delete_blob(blob_name)

    return len(expired_blobs)
