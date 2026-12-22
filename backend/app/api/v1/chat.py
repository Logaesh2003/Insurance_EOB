"""Grounded RAG chat history & streaming SSE endpoint."""

import uuid

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.deps import get_current_user, rate_limit_chat
from app.core.exceptions import NotFoundError, ValidationAppError
from app.core.logging import new_correlation_id
from app.db.models import ChatMessage, ChatSession, Document, User
from app.db.session import get_db, get_session_factory
from app.schemas.chat import (
    ChatCitation,
    ChatHistoryResponse,
    ChatMessageResponse,
    ChatStreamRequest,
)
from app.services.budget_service import BudgetService
from app.services.rag_service import RAGService

router = APIRouter(prefix="/documents", tags=["chat"])


def get_rag_service() -> RAGService:
    factory = get_session_factory()
    return RAGService(session_factory=factory, budget_service=BudgetService(factory))


@router.get("/{doc_id}/chat", response_model=ChatHistoryResponse)
async def get_chat_history(
    doc_id: uuid.UUID,
    current_user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> ChatHistoryResponse:
    doc_res = await db.execute(
        select(Document.id).where(Document.id == doc_id, Document.user_id == current_user.id)
    )
    if doc_res.scalar_one_or_none() is None:
        raise NotFoundError("Document not found.")

    sess_res = await db.execute(
        select(ChatSession).where(
            ChatSession.document_id == doc_id,
            ChatSession.user_id == current_user.id,
        )
    )
    chat_session = sess_res.scalar_one_or_none()
    if chat_session is None:
        return ChatHistoryResponse(session_id=None, document_id=doc_id, messages=[])

    msg_res = await db.execute(
        select(ChatMessage)
        .where(
            ChatMessage.session_id == chat_session.id,
            ChatMessage.user_id == current_user.id,
        )
        .order_by(ChatMessage.created_at.asc())
    )
    messages = [
        ChatMessageResponse(
            id=m.id,
            role=m.role,
            content=m.content,
            citations=[ChatCitation(**c) for c in (m.citations or [])],
            created_at=m.created_at,
        )
        for m in msg_res.scalars().all()
    ]
    return ChatHistoryResponse(session_id=chat_session.id, document_id=doc_id, messages=messages)


@router.post("/{doc_id}/chat/stream")
async def stream_chat(
    doc_id: uuid.UUID,
    payload: ChatStreamRequest,
    current_user: User = Depends(rate_limit_chat),
    db: AsyncSession = Depends(get_db),
    rag_service: RAGService = Depends(get_rag_service),
) -> StreamingResponse:
    res = await db.execute(
        select(Document).where(Document.id == doc_id, Document.user_id == current_user.id)
    )
    doc = res.scalar_one_or_none()
    if doc is None:
        raise NotFoundError("Document not found.")
    if doc.status != "READY":
        raise ValidationAppError(
            "Document is still processing. Please wait until analysis is ready.",
            error_code="DOCUMENT_NOT_READY",
        )

    # Release the request connection before nested budget/retrieval sessions and SSE.
    user_id = current_user.id
    db.expunge(doc)
    await db.rollback()
    ctx = await rag_service.prepare_chat_stream(
        user_id=user_id,
        document=doc,
        question=payload.question.strip(),
        correlation_id=new_correlation_id(),
    )

    return StreamingResponse(
        rag_service.stream_prepared_chat(ctx),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
