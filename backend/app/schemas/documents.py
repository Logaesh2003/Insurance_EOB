import re
import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field, field_validator


class InitiateUploadRequest(BaseModel):
    filename: str = Field(min_length=1, max_length=255)
    file_size_bytes: int = Field(gt=0)
    sha256_hash: str = Field(min_length=64, max_length=64)

    @field_validator("filename")
    @classmethod
    def validate_pdf_filename(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned.lower().endswith(".pdf"):
            raise ValueError("Only .pdf files are supported.")
        return cleaned

    @field_validator("sha256_hash")
    @classmethod
    def validate_sha256(cls, v: str) -> str:
        lowered = v.strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", lowered):
            raise ValueError("sha256_hash must be a 64-character lowercase hex digest.")
        return lowered


class LineItemResponse(BaseModel):
    id: uuid.UUID
    line_number: int
    service_date: str | None
    cpt_code: str | None
    description: str
    billed_amount: float
    allowed_amount: float
    insurance_paid: float
    deductible_amount: float
    copay_amount: float
    coinsurance_amount: float
    patient_responsibility: float
    status: str
    remark_code: str | None
    remark_explanation: str | None
    page_number: int


class DocumentSummaryResponse(BaseModel):
    id: uuid.UUID
    filename: str
    sha256_hash: str
    file_size_bytes: int
    page_count: int | None
    status: str
    error_message: str | None
    insurer_name: str | None
    plan_name: str | None
    claim_number: str | None
    statement_date: str | None
    service_date_range: str | None
    provider_name: str | None
    network_status: str | None
    created_at: datetime
    updated_at: datetime


class DocumentDetailResponse(DocumentSummaryResponse):
    extracted_metrics: dict[str, Any] | None
    benefits_summary: dict[str, Any] | None
    line_items: list[LineItemResponse]


class InitiateUploadResponse(BaseModel):
    document: DocumentSummaryResponse
    upload_url: str | None
    upload_headers: dict[str, str]
    deduplicated: bool
    expires_at: datetime | None


class ConfirmUploadResponse(BaseModel):
    document: DocumentSummaryResponse
    queued: bool
    correlation_id: str | None


class ChunkCitationSnippet(BaseModel):
    page_number: int
    section_title: str | None
    content: str
