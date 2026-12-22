"""FastAPI dependencies for auth, rate limiting, and serialization helpers."""

import uuid

import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.exceptions import AuthenticationError
from app.core.rate_limiter import enforce_rate_limit
from app.core.security import decode_access_token
from app.db.models import Document, User
from app.db.session import get_db
from app.schemas.auth import QuotaSummary, UserProfile
from app.schemas.documents import DocumentDetailResponse, DocumentSummaryResponse, LineItemResponse

bearer_scheme = HTTPBearer(auto_error=False)


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


async def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: AsyncSession = Depends(get_db),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError("Authentication required.")
    try:
        payload = decode_access_token(credentials.credentials)
        user_id = uuid.UUID(payload["sub"])
    except (jwt.PyJWTError, KeyError, ValueError) as exc:
        raise AuthenticationError("Invalid or expired access token.") from exc

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise AuthenticationError("Account not found.")
    return user


async def rate_limit_auth(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> None:
    settings = get_settings()
    ip = get_client_ip(request)
    await enforce_rate_limit(
        session=db,
        bucket_key=f"auth:ip:{ip}",
        limit=settings.rate_limit_auth_per_min,
        window_seconds=60,
    )


async def rate_limit_upload(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> User:
    settings = get_settings()
    await enforce_rate_limit(
        session=db,
        bucket_key=f"upload:user:{current_user.id}",
        limit=settings.rate_limit_upload_per_min,
        window_seconds=60,
    )
    return current_user


async def rate_limit_chat(
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> User:
    settings = get_settings()
    await enforce_rate_limit(
        session=db,
        bucket_key=f"chat:user:{current_user.id}",
        limit=settings.rate_limit_chat_per_min,
        window_seconds=60,
    )
    return current_user


def build_user_profile(user: User) -> UserProfile:
    settings = get_settings()
    remaining = max(
        0,
        settings.max_ai_budget_micros - (user.ai_spent_micros + user.ai_reserved_micros),
    )
    return UserProfile(
        id=user.id,
        username=user.username,
        created_at=user.created_at,
        quotas=QuotaSummary(
            documents_used=user.documents_quota_used,
            documents_limit=settings.max_documents_per_user,
            ai_spent_micros=user.ai_spent_micros,
            ai_reserved_micros=user.ai_reserved_micros,
            ai_budget_limit_micros=settings.max_ai_budget_micros,
            ai_remaining_micros=remaining,
        ),
    )


def to_document_summary(doc: Document) -> DocumentSummaryResponse:
    return DocumentSummaryResponse(
        id=doc.id,
        filename=doc.filename,
        sha256_hash=doc.sha256_hash,
        file_size_bytes=doc.file_size_bytes,
        page_count=doc.page_count,
        status=doc.status,
        error_message=doc.error_message,
        insurer_name=doc.insurer_name,
        plan_name=doc.plan_name,
        claim_number=doc.claim_number,
        statement_date=doc.statement_date,
        service_date_range=doc.service_date_range,
        provider_name=doc.provider_name,
        network_status=doc.network_status,
        created_at=doc.created_at,
        updated_at=doc.updated_at,
    )


def to_document_detail(doc: Document) -> DocumentDetailResponse:
    return DocumentDetailResponse(
        **to_document_summary(doc).model_dump(),
        extracted_metrics=doc.extracted_metrics,
        benefits_summary=doc.benefits_summary,
        line_items=[
            LineItemResponse(
                id=item.id,
                line_number=item.line_number,
                service_date=item.service_date,
                cpt_code=item.cpt_code,
                description=item.description,
                billed_amount=float(item.billed_amount),
                allowed_amount=float(item.allowed_amount),
                insurance_paid=float(item.insurance_paid),
                deductible_amount=float(item.deductible_amount),
                copay_amount=float(item.copay_amount),
                coinsurance_amount=float(item.coinsurance_amount),
                patient_responsibility=float(item.patient_responsibility),
                status=item.status,
                remark_code=item.remark_code,
                remark_explanation=item.remark_explanation,
                page_number=item.page_number,
            )
            for item in doc.line_items
        ],
    )
