import asyncio
import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update

from app.db.models import Document
from app.services.cleanup_service import expire_stale_initiated_uploads
from tests.conftest import FakeBlobStorageService, FakeQueueService, make_valid_pdf_bytes


async def _register_and_token(client: AsyncClient, username: str) -> str:
    res = await client.post(
        "/api/v1/auth/register",
        json={"username": username, "password": "Password123!"},
    )
    assert res.status_code == 201
    return res.json()["access_token"]


@pytest.mark.asyncio
async def test_idempotency_key_and_sha256_deduplication(client: AsyncClient, test_db):
    token = await _register_and_token(client, "idem_user")
    headers = {"Authorization": f"Bearer {token}"}

    pdf_a = make_valid_pdf_bytes(1)
    sha_a = hashlib.sha256(pdf_a).hexdigest()
    key1 = str(uuid.uuid4())

    payload_a = {
        "filename": "eob_claim_1.pdf",
        "file_size_bytes": len(pdf_a),
        "sha256_hash": sha_a,
    }

    # 1. First request succeeds (201) and uses 1 quota slot
    r1 = await client.post(
        "/api/v1/documents/initiate",
        headers={**headers, "Idempotency-Key": key1},
        json=payload_a,
    )
    assert r1.status_code == 201
    assert r1.json()["deduplicated"] is False

    # 2. Replay same key + same payload -> returns exact cached 201 without consuming another slot
    r2 = await client.post(
        "/api/v1/documents/initiate",
        headers={**headers, "Idempotency-Key": key1},
        json=payload_a,
    )
    assert r2.status_code == 201
    assert r2.json()["document"]["id"] == r1.json()["document"]["id"]

    # 3. Reuse same key with DIFFERENT payload -> 409 Conflict
    r_conflict = await client.post(
        "/api/v1/documents/initiate",
        headers={**headers, "Idempotency-Key": key1},
        json={**payload_a, "filename": "different.pdf"},
    )
    assert r_conflict.status_code == 409
    assert r_conflict.json()["error_code"] == "IDEMPOTENCY_CONFLICT"

    # 4. New key + identical sha256_hash -> 200 OK deduplicated, quota stays 1
    r_dedup = await client.post(
        "/api/v1/documents/initiate",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json=payload_a,
    )
    assert r_dedup.status_code == 200
    assert r_dedup.json()["deduplicated"] is True
    assert r_dedup.json()["document"]["id"] == r1.json()["document"]["id"]

    me_res = await client.get("/api/v1/auth/me", headers=headers)
    assert me_res.json()["quotas"]["documents_used"] == 1


@pytest.mark.asyncio
async def test_three_document_cap_deletion_and_stale_expiry(
    client: AsyncClient,
    test_db,
    fake_blob: FakeBlobStorageService,
):
    token = await _register_and_token(client, "quota_user")
    headers = {"Authorization": f"Bearer {token}"}

    doc_ids: list[str] = []
    for idx in range(3):
        raw = f"%PDF-1.4 sample {idx}".encode()
        sha = hashlib.sha256(raw).hexdigest()
        r = await client.post(
            "/api/v1/documents/initiate",
            headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
            json={
                "filename": f"doc_{idx}.pdf",
                "file_size_bytes": len(raw),
                "sha256_hash": sha,
            },
        )
        assert r.status_code == 201
        doc_ids.append(r.json()["document"]["id"])

    # 4th upload rejected with 403 DOCUMENT_QUOTA_EXCEEDED
    raw4 = b"%PDF-1.4 sample 4"
    r4 = await client.post(
        "/api/v1/documents/initiate",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "filename": "doc_4.pdf",
            "file_size_bytes": len(raw4),
            "sha256_hash": hashlib.sha256(raw4).hexdigest(),
        },
    )
    assert r4.status_code == 403
    assert r4.json()["error_code"] == "DOCUMENT_QUOTA_EXCEEDED"

    # User-initiated delete does NOT reset the 3-document cap
    del_res = await client.delete(f"/api/v1/documents/{doc_ids[0]}", headers=headers)
    assert del_res.status_code == 204
    r_after_del = await client.post(
        "/api/v1/documents/initiate",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "filename": "doc_after_del.pdf",
            "file_size_bytes": len(raw4),
            "sha256_hash": hashlib.sha256(raw4).hexdigest(),
        },
    )
    assert r_after_del.status_code == 403

    # Stale INITIATED cleanup (>15m) DOES mark EXPIRED and release reserved slot
    stale_time = datetime.now(UTC) - timedelta(minutes=20)
    async with test_db() as session, session.begin():
        await session.execute(
            update(Document)
            .where(Document.id == uuid.UUID(doc_ids[1]))
            .values(created_at=stale_time)
        )

    expired_count = await expire_stale_initiated_uploads(test_db, fake_blob)
    assert expired_count == 1

    # Now 1 slot is freed (3 - 1 = 2 used), so a new upload succeeds!
    r_after_expiry = await client.post(
        "/api/v1/documents/initiate",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "filename": "doc_after_expiry.pdf",
            "file_size_bytes": len(raw4),
            "sha256_hash": hashlib.sha256(raw4).hexdigest(),
        },
    )
    assert r_after_expiry.status_code == 201


@pytest.mark.asyncio
async def test_confirm_pdf_validation_and_idempotency(
    client: AsyncClient,
    test_db,
    fake_blob: FakeBlobStorageService,
    fake_queue: FakeQueueService,
):
    token = await _register_and_token(client, "confirm_user")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Non-PDF magic bytes rejected
    bad_bytes = b"NOT_A_PDF_FILE"
    init_bad = await client.post(
        "/api/v1/documents/initiate",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "filename": "fake.pdf",
            "file_size_bytes": len(bad_bytes),
            "sha256_hash": hashlib.sha256(bad_bytes).hexdigest(),
        },
    )
    bad_id = init_bad.json()["document"]["id"]
    async with test_db() as session:
        doc = (
            await session.execute(select(Document).where(Document.id == uuid.UUID(bad_id)))
        ).scalar_one()
        fake_blob.put_blob_sync(doc.blob_name, bad_bytes)

    c_bad = await client.post(f"/api/v1/documents/{bad_id}/confirm", headers=headers)
    assert c_bad.status_code == 422
    assert c_bad.json()["error_code"] == "INVALID_PDF_MAGIC_BYTES"

    # 2. >40 pages rejected to protect 500-page S0 quota
    big_pdf = make_valid_pdf_bytes(41)
    init_big = await client.post(
        "/api/v1/documents/initiate",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "filename": "too_many_pages.pdf",
            "file_size_bytes": len(big_pdf),
            "sha256_hash": hashlib.sha256(big_pdf).hexdigest(),
        },
    )
    big_id = init_big.json()["document"]["id"]
    async with test_db() as session:
        doc = (
            await session.execute(select(Document).where(Document.id == uuid.UUID(big_id)))
        ).scalar_one()
        fake_blob.put_blob_sync(doc.blob_name, big_pdf)

    c_big = await client.post(f"/api/v1/documents/{big_id}/confirm", headers=headers)
    assert c_big.status_code == 422
    assert c_big.json()["error_code"] == "PDF_PAGE_LIMIT_EXCEEDED"

    # 3. Valid 40-page PDF confirms cleanly and second confirm is idempotent
    good_pdf = make_valid_pdf_bytes(40)
    init_good = await client.post(
        "/api/v1/documents/initiate",
        headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
        json={
            "filename": "valid_eob.pdf",
            "file_size_bytes": len(good_pdf),
            "sha256_hash": hashlib.sha256(good_pdf).hexdigest(),
        },
    )
    good_id = init_good.json()["document"]["id"]
    async with test_db() as session:
        doc = (
            await session.execute(select(Document).where(Document.id == uuid.UUID(good_id)))
        ).scalar_one()
        fake_blob.put_blob_sync(doc.blob_name, good_pdf)

    c1 = await client.post(f"/api/v1/documents/{good_id}/confirm", headers=headers)
    assert c1.status_code == 200
    assert c1.json()["queued"] is True
    assert c1.json()["document"]["page_count"] == 40
    assert c1.json()["document"]["status"] == "QUEUED"
    assert len(fake_queue.enqueued) == 1

    c2 = await client.post(f"/api/v1/documents/{good_id}/confirm", headers=headers)
    assert c2.status_code == 200
    assert c2.json()["queued"] is False
    assert len(fake_queue.enqueued) == 1


@pytest.mark.asyncio
async def test_concurrent_initiate_respects_three_doc_cap(client: AsyncClient):
    token = await _register_and_token(client, "race_user")
    headers = {"Authorization": f"Bearer {token}"}

    async def initiate_one(idx: int):
        raw = f"%PDF-1.4 concurrent {idx}".encode()
        return await client.post(
            "/api/v1/documents/initiate",
            headers={**headers, "Idempotency-Key": str(uuid.uuid4())},
            json={
                "filename": f"race_{idx}.pdf",
                "file_size_bytes": len(raw),
                "sha256_hash": hashlib.sha256(raw).hexdigest(),
            },
        )

    responses = await asyncio.gather(*(initiate_one(i) for i in range(6)))
    statuses = [r.status_code for r in responses]
    assert statuses.count(201) == 3
    assert statuses.count(403) == 3

    me_res = await client.get("/api/v1/auth/me", headers=headers)
    assert me_res.json()["quotas"]["documents_used"] == 3
