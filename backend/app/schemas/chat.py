import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class ChatCitation(BaseModel):
    page_number: int
    section_title: str | None = None
    snippet: str


class ChatMessageResponse(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    citations: list[ChatCitation]
    created_at: datetime


class ChatHistoryResponse(BaseModel):
    session_id: uuid.UUID | None
    document_id: uuid.UUID
    messages: list[ChatMessageResponse]


class ChatStreamRequest(BaseModel):
    question: str = Field(min_length=1, max_length=2000)

    @field_validator("question")
    @classmethod
    def strip_question(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("Question must not be blank")
        return value.strip()
