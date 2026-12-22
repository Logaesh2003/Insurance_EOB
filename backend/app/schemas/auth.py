import re
import uuid
from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class RegisterRequest(BaseModel):
    username: str = Field(min_length=3, max_length=32)
    password: str = Field(min_length=8, max_length=128)

    @field_validator("username")
    @classmethod
    def validate_username(cls, v: str) -> str:
        cleaned = v.strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,31}", cleaned):
            raise ValueError(
                "Username must be 3-32 characters using letters, numbers, '.', '_' or '-'."
            )
        return cleaned


class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=128)

    @field_validator("username")
    @classmethod
    def normalize_username(cls, v: str) -> str:
        return v.strip().lower()


class QuotaSummary(BaseModel):
    documents_used: int
    documents_limit: int
    ai_spent_micros: int
    ai_reserved_micros: int
    ai_budget_limit_micros: int
    ai_remaining_micros: int


class UserProfile(BaseModel):
    id: uuid.UUID
    username: str
    created_at: datetime
    quotas: QuotaSummary


class AuthResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserProfile
