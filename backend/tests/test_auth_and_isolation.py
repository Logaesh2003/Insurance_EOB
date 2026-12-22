import hashlib
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select

from app.core.security import hash_password, verify_password
from app.db.models import RefreshToken
from tests.conftest import FakeBlobStorageService, make_valid_pdf_bytes


def test_argon2id_password_hashing():
    hashed = hash_password("StrongPass123!")
    assert hashed.startswith("$argon2id$")
    assert verify_password("StrongPass123!", hashed) is True
    assert verify_password("WrongPass!", hashed) is False


@pytest.mark.asyncio
async def test_auth_lifecycle_and_refresh_reuse_revocation(client: AsyncClient, test_db):
    # Register user
    reg = await client.post(
        "/api/v1/auth/register",
        json={"username": "alice_member", "password": "MySecurePassword1!"},
    )
    assert reg.status_code == 201
    data = reg.json()
    assert data["token_type"] == "bearer"
    assert data["expires_in"] == 900
    assert data["user"]["username"] == "alice_member"
    assert "refresh_token" in reg.cookies

    first_refresh = reg.cookies["refresh_token"]

    # Duplicate username rejected
    dup = await client.post(
        "/api/v1/auth/register",
        json={"username": "alice_member", "password": "MySecurePassword1!"},
    )
    assert dup.status_code == 409

    # Rotate refresh token
    ref1 = await client.post("/api/v1/auth/refresh", cookies={"refresh_token": first_refresh})
    assert ref1.status_code == 200
    second_refresh = ref1.cookies["refresh_token"]
    assert second_refresh != first_refresh

    # Reuse old rotated refresh token -> revokes entire family
    reuse = await client.post("/api/v1/auth/refresh", cookies={"refresh_token": first_refresh})
    assert reuse.status_code == 401
    assert reuse.json()["error_code"] == "REFRESH_REUSED"

    # Even the previously valid second refresh token is now revoked!
    after_reuse = await client.post(
        "/api/v1/auth/refresh", cookies={"refresh_token": second_refresh}
    )
    assert after_reuse.status_code == 401

    async with test_db() as session:
        tokens = (await session.execute(select(RefreshToken))).scalars().all()
        assert all(t.revoked_at is not None for t in tokens)


@pytest.mark.asyncio
async def test_strict_tenant_isolation(
    client: AsyncClient,
    test_db,
    fake_blob: FakeBlobStorageService,
):
    alice_reg = await client.post(
        "/api/v1/auth/register",
        json={"username": "alice_iso", "password": "Password123!"},
    )
    bob_reg = await client.post(
        "/api/v1/auth/register",
        json={"username": "bob_iso", "password": "Password123!"},
    )
    alice_token = alice_reg.json()["access_token"]
    bob_token = bob_reg.json()["access_token"]

    pdf_bytes = make_valid_pdf_bytes(1)
    sha = hashlib.sha256(pdf_bytes).hexdigest()
    init_res = await client.post(
        "/api/v1/documents/initiate",
        headers={
            "Authorization": f"Bearer {alice_token}",
            "Idempotency-Key": str(uuid.uuid4()),
        },
        json={
            "filename": "alice_eob.pdf",
            "file_size_bytes": len(pdf_bytes),
            "sha256_hash": sha,
        },
    )
    assert init_res.status_code == 201
    doc_id = init_res.json()["document"]["id"]

    # Bob cannot read, confirm, delete, query chunks, or access chat of Alice's doc
    bob_headers = {"Authorization": f"Bearer {bob_token}"}
    assert (await client.get(f"/api/v1/documents/{doc_id}", headers=bob_headers)).status_code == 404
    assert (
        await client.post(f"/api/v1/documents/{doc_id}/confirm", headers=bob_headers)
    ).status_code == 404
    assert (
        await client.delete(f"/api/v1/documents/{doc_id}", headers=bob_headers)
    ).status_code == 404
    assert (
        await client.get(f"/api/v1/documents/{doc_id}/chunks?page=1", headers=bob_headers)
    ).status_code == 404
    assert (
        await client.get(f"/api/v1/documents/{doc_id}/chat", headers=bob_headers)
    ).status_code == 404
    assert (
        await client.post(
            f"/api/v1/documents/{doc_id}/chat/stream",
            headers=bob_headers,
            json={"question": "What did Alice pay?"},
        )
    ).status_code == 404
