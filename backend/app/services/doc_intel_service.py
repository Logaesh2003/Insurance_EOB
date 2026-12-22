"""Azure Document Intelligence layout extraction (S0 tier, markdown output)."""

import logging
import re
import socket
import uuid

from azure.ai.documentintelligence.aio import DocumentIntelligenceClient
from azure.ai.documentintelligence.models import (
    AnalyzeDocumentRequest,
    DocumentContentFormat,
)
from azure.core.credentials import AzureKeyCredential
from azure.core.exceptions import HttpResponseError, ServiceRequestError
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_random_exponential,
)

from app.core.config import get_settings
from app.core.exceptions import ServiceConfigurationError
from app.core.pricing import calculate_doc_intel_cost_micros
from app.services.budget_service import BudgetService

logger = logging.getLogger(__name__)


def _is_dns_error(exc: BaseException) -> bool:
    seen: set[int] = set()
    cur: BaseException | None = exc
    while cur is not None and id(cur) not in seen:
        seen.add(id(cur))
        if isinstance(cur, socket.gaierror):
            return True
        if "getaddrinfo failed" in str(cur).lower() or "dnserror" in type(cur).__name__.lower():
            return True
        cur = cur.__cause__ or cur.__context__
    return False


def _is_transient_azure_error(exc: BaseException) -> bool:
    if isinstance(exc, ServiceConfigurationError):
        return False
    if _is_dns_error(exc):
        return False
    if isinstance(exc, (ServiceRequestError, TimeoutError)):
        return True
    if isinstance(exc, HttpResponseError):
        return exc.status_code in (408, 429, 500, 502, 503, 504)
    return False


def split_markdown_pages(markdown: str) -> list[tuple[int, str]]:
    """Split Azure Document Intelligence markdown output on <!-- PageBreak --> markers."""
    if not markdown:
        return []
    raw_pages = re.split(r"<!--\s*PageBreak\s*-->", markdown, flags=re.IGNORECASE)
    pages: list[tuple[int, str]] = []
    for idx, page_text in enumerate(raw_pages, start=1):
        cleaned = page_text.strip()
        if cleaned:
            pages.append((idx, cleaned))
    return pages


class DocumentIntelligenceService:
    """Extracts layout-aware markdown from EOB PDFs using Azure Document Intelligence S0."""

    def __init__(self, budget_service: BudgetService) -> None:
        self._settings = get_settings()
        self._budget = budget_service

    def _build_client(self) -> DocumentIntelligenceClient:
        if not self._settings.is_doc_intel_configured():
            raise ServiceConfigurationError(
                "Azure Document Intelligence is not configured. Set valid "
                "AZURE_DOC_INTEL_ENDPOINT and AZURE_DOC_INTEL_API_KEY values in .env.",
                error_code="DOC_INTEL_NOT_CONFIGURED",
            )
        return DocumentIntelligenceClient(
            endpoint=self._settings.azure_doc_intel_endpoint,
            credential=AzureKeyCredential(self._settings.azure_doc_intel_api_key),
        )

    @retry(
        retry=retry_if_exception(_is_transient_azure_error),
        wait=wait_random_exponential(multiplier=1, min=1, max=12),
        stop=stop_after_attempt(4),
        reraise=True,
    )
    async def _call_analyze_layout(self, pdf_bytes: bytes) -> tuple[str, int]:
        async with self._build_client() as client:
            poller = await client.begin_analyze_document(
                "prebuilt-layout",
                body=AnalyzeDocumentRequest(bytes_source=pdf_bytes),
                output_content_format=DocumentContentFormat.MARKDOWN,
            )
            result = await poller.result()
            markdown = result.content or ""
            pages = (
                len(result.pages) if result.pages else max(1, len(split_markdown_pages(markdown)))
            )
            return markdown, pages

    async def extract_markdown(
        self,
        *,
        user_id: uuid.UUID,
        document_id: uuid.UUID,
        pdf_bytes: bytes,
        expected_pages: int,
        correlation_id: str | None = None,
    ) -> tuple[str, int]:
        """Reserve budget, run prebuilt-layout markdown extraction, and settle exact page cost."""
        if not self._settings.is_doc_intel_configured():
            raise ServiceConfigurationError(
                "Azure Document Intelligence is not configured. Set valid "
                "AZURE_DOC_INTEL_ENDPOINT and AZURE_DOC_INTEL_API_KEY values in .env.",
                error_code="DOC_INTEL_NOT_CONFIGURED",
            )
        estimated_cost = calculate_doc_intel_cost_micros(expected_pages)
        reservation = await self._budget.reserve(
            user_id=user_id,
            document_id=document_id,
            operation="doc_intel_layout",
            model_name="prebuilt-layout",
            estimated_cost_micros=estimated_cost,
            correlation_id=correlation_id,
        )

        try:
            markdown, actual_pages = await self._call_analyze_layout(pdf_bytes)
            actual_cost = calculate_doc_intel_cost_micros(actual_pages)
            await self._budget.settle(
                ledger_id=reservation.ledger_id,
                actual_cost_micros=actual_cost,
                pages_processed=actual_pages,
            )
            logger.info(
                "Document Intelligence layout extraction succeeded",
                extra={
                    "user_id": str(user_id),
                    "document_id": str(document_id),
                    "correlation_id": correlation_id,
                },
            )
            return markdown, actual_pages
        except BaseException:
            await self._budget.refund(ledger_id=reservation.ledger_id)
            raise
