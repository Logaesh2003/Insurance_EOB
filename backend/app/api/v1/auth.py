import uuid
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Cookie, Depends, Response
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.deps import build_user_profile, get_current_user, rate_limit_auth
from app.core.config import get_settings
from app.core.exceptions import AppError, AuthenticationError
from app.core.security import (
    create_access_token,
    generate_refresh_token,
    hash_password,
    hash_token,
    needs_rehash,
    verify_password,
)
from app.db.models import RefreshToken, User
from app.db.session import get_db
from app.schemas.auth import AuthResponse, LoginRequest, RegisterRequest, UserProfile

router = APIRouter(prefix="/auth", tags=["auth"])

REFRESH_COOKIE_NAME = "refresh_token"


def _set_refresh_cookie(response: Response, raw_token: str) -> None:
    settings = get_settings()
    response.set_cookie(
        key=REFRESH_COOKIE_NAME,
        value=raw_token,
        max_age=settings.refresh_token_expire_days * 86400,
        httponly=True,
        secure=settings.cookie_secure,
        samesite=settings.cookie_samesite,
        domain=settings.cookie_domain,
        path="/api/v1/auth",
    )


def _clear_refresh_cookie(response: Response) -> None:
    settings = get_settings()
    response.delete_cookie(
        key=REFRESH_COOKIE_NAME,
        domain=settings.cookie_domain,
        path="/api/v1/auth",
    )


async def _issue_token_pair(
    db: AsyncSession,
    response: Response,
    user: User,
    family_id: uuid.UUID | None = None,
) -> tuple[AuthResponse, uuid.UUID]:
    settings = get_settings()
    raw_refresh = generate_refresh_token()
    refresh_row = RefreshToken(
        user_id=user.id,
        family_id=family_id or uuid.uuid4(),
        token_hash=hash_token(raw_refresh),
        expires_at=datetime.now(UTC) + timedelta(days=settings.refresh_token_expire_days),
    )
    db.add(refresh_row)
    await db.flush()

    access_token, expires_in = create_access_token(user.id, user.username)
    _set_refresh_cookie(response, raw_refresh)
    return (
        AuthResponse(
            access_token=access_token,
            expires_in=expires_in,
            user=build_user_profile(user),
        ),
        refresh_row.id,
    )


@router.post("/register", response_model=AuthResponse, status_code=201)
async def register(
    payload: RegisterRequest,
    response: Response,
    _: None = Depends(rate_limit_auth),
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    existing = await db.execute(select(User).where(User.username == payload.username))
    if existing.scalar_one_or_none() is not None:
        raise AppError(
            status_code=409,
            error_code="USERNAME_TAKEN",
            message="This username is already registered.",
        )

    user = User(
        username=payload.username,
        password_hash=hash_password(payload.password),
    )
    db.add(user)
    await db.flush()
    auth_resp, _ = await _issue_token_pair(db, response, user)
    await db.commit()
    return auth_resp


@router.post("/login", response_model=AuthResponse)
async def login(
    payload: LoginRequest,
    response: Response,
    _: None = Depends(rate_limit_auth),
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    result = await db.execute(select(User).where(User.username == payload.username))
    user = result.scalar_one_or_none()
    if user is None or not verify_password(payload.password, user.password_hash):
        raise AuthenticationError("Invalid username or password.")

    if needs_rehash(user.password_hash):
        user.password_hash = hash_password(payload.password)

    auth_resp, _ = await _issue_token_pair(db, response, user)
    await db.commit()
    return auth_resp


@router.post("/refresh", response_model=AuthResponse)
async def refresh(
    response: Response,
    refresh_token: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    _: None = Depends(rate_limit_auth),
    db: AsyncSession = Depends(get_db),
) -> AuthResponse:
    if not refresh_token:
        raise AuthenticationError("Refresh token missing.", error_code="REFRESH_MISSING")

    token_digest = hash_token(refresh_token)
    res = await db.execute(
        select(RefreshToken).where(RefreshToken.token_hash == token_digest).with_for_update()
    )
    stored = res.scalar_one_or_none()
    if stored is None:
        _clear_refresh_cookie(response)
        raise AuthenticationError("Invalid refresh token.", error_code="REFRESH_INVALID")

    now = datetime.now(UTC)
    if stored.revoked_at is not None:
        # Token reuse detected: revoke the entire token family immediately
        await db.execute(
            update(RefreshToken)
            .where(
                RefreshToken.family_id == stored.family_id,
                RefreshToken.revoked_at.is_(None),
            )
            .values(revoked_at=now)
        )
        await db.commit()
        _clear_refresh_cookie(response)
        raise AuthenticationError(
            "Refresh token reuse detected. Please sign in again.",
            error_code="REFRESH_REUSED",
        )

    expires_at = stored.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at <= now:
        stored.revoked_at = now
        await db.commit()
        _clear_refresh_cookie(response)
        raise AuthenticationError("Refresh token expired.", error_code="REFRESH_EXPIRED")

    user_res = await db.execute(select(User).where(User.id == stored.user_id))
    user = user_res.scalar_one_or_none()
    if user is None:
        _clear_refresh_cookie(response)
        raise AuthenticationError("Account not found.")

    stored.revoked_at = now
    auth_resp, new_id = await _issue_token_pair(db, response, user, family_id=stored.family_id)
    stored.replaced_by_id = new_id
    await db.commit()
    return auth_resp


@router.post("/logout", status_code=204)
async def logout(
    response: Response,
    refresh_token: str | None = Cookie(default=None, alias=REFRESH_COOKIE_NAME),
    db: AsyncSession = Depends(get_db),
) -> None:
    if refresh_token:
        token_digest = hash_token(refresh_token)
        await db.execute(
            update(RefreshToken)
            .where(RefreshToken.token_hash == token_digest, RefreshToken.revoked_at.is_(None))
            .values(revoked_at=datetime.now(UTC))
        )
        await db.commit()
    _clear_refresh_cookie(response)


@router.get("/me", response_model=UserProfile)
async def me(current_user: User = Depends(get_current_user)) -> UserProfile:
    return build_user_profile(current_user)
