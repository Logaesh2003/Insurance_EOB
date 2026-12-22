"""Structured EOB financial metrics & plain-English benefits synthesis via gpt-4.1-mini."""

import logging
import uuid

import tiktoken
from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncAzureOpenAI,
    RateLimitError,
)
from tenacity import (
    retry,
    retry_if_exception,
    stop_after_attempt,
    wait_random_exponential,
)

from app.core.config import get_settings
from app.core.exceptions import ServiceConfigurationError
from app.core.pricing import calculate_llm_cost_micros, estimate_llm_cost_micros
from app.schemas.eob import AlertActionItem, EOBExtractionLLM
from app.services.budget_service import BudgetService

logger = logging.getLogger(__name__)

EOB_EXTRACTION_SYSTEM_PROMPT = """You are an expert healthcare insurance Explanation of Benefits (EOB) analyst.
Extract exact financial data, claim line items, and plain-English benefits insights from the provided EOB markdown.

Rules:
1. Never invent dollar amounts or claim codes not present in the EOB text. Use 0.0 for missing numeric amounts on summary fields, or null for unavailable YTD/OOP limit trackers.
2. Separate billed charges, network discounts (contractual write-offs / allowed reductions), allowed amounts, plan paid amounts, deductible, copay, coinsurance, and patient responsibility accurately.
3. Compute total_member_savings = network_discount + insurance_paid.
4. Compute effective_coverage_pct = ((network_discount + insurance_paid) / total_billed) * 100 when total_billed > 0, else 0.0.
5. In benefits_summary.plain_english_summary, write 2-3 clear, jargon-free sentences summarizing what happened on this claim.
6. In benefits_summary.key_benefits_applied, highlight concrete benefits (e.g., In-Network Negotiated Discount, Preventive Coverage, Deductible Credit, Coinsurance Split).
7. In benefits_summary.why_you_owe_breakdown, explain each component making up patient_responsibility.
8. In benefits_summary.alerts_and_action_items, flag denied lines, out-of-network charges, missing/unclear remark codes, or billing discrepancies with actionable advice (e.g., remind the user an EOB is not a bill and to verify against any provider invoice).
9. Annotate each line item with its 1-based page_number inferred from <!-- PageBreak --> markers."""


def _is_transient_openai_error(exc: BaseException) -> bool:
    if isinstance(exc, (APIConnectionError, APITimeoutError, RateLimitError)):
        return True
    if isinstance(exc, APIStatusError):
        return exc.status_code in (408, 429, 500, 502, 503, 504)
    return False


def count_tokens(text: str) -> int:
    try:
        enc = tiktoken.get_encoding("o200k_base")
    except Exception:
        enc = tiktoken.get_encoding("cl100k_base")
    return len(enc.encode(text))


def reconcile_eob_extraction(parsed: EOBExtractionLLM) -> EOBExtractionLLM:
    """Verify financial math consistency and flag arithmetic discrepancies automatically."""
    m = parsed.metrics

    # Ensure consistent savings & coverage percentage
    computed_savings = round(max(0.0, m.network_discount) + max(0.0, m.insurance_paid), 2)
    m.total_member_savings = computed_savings

    if m.total_billed > 0:
        m.effective_coverage_pct = round(min(100.0, (computed_savings / m.total_billed) * 100.0), 1)
    else:
        m.effective_coverage_pct = 0.0

    # Discrepancy check: billed - discount - paid != patient_responsibility
    if m.total_billed > 0:
        expected_patient = round(m.total_billed - m.network_discount - m.insurance_paid, 2)
        diff = round(abs(expected_patient - m.patient_responsibility), 2)
        if diff > 0.05:
            already_flagged = any(
                "discrepancy" in item.title.lower() or "math" in item.title.lower()
                for item in parsed.benefits_summary.alerts_and_action_items
            )
            if not already_flagged:
                parsed.benefits_summary.alerts_and_action_items.append(
                    AlertActionItem(
                        severity="warning",
                        title="Claim math discrepancy detected",
                        description=(
                            f"Billed (${m.total_billed:,.2f}) minus network discount "
                            f"(${m.network_discount:,.2f}) and plan paid (${m.insurance_paid:,.2f}) "
                            f"equals ${expected_patient:,.2f}, which differs from the stated "
                            f"patient responsibility (${m.patient_responsibility:,.2f}) by ${diff:,.2f}."
                        ),
                        suggested_action=(
                            "Wait for an itemized provider bill before paying, and call your "
                            "insurer to clarify any non-covered or interest/adjustment lines."
                        ),
                    )
                )

    return parsed


class EOBAnalyzerService:
    """Extracts structured EOB financial metrics and benefits explanations with gpt-4.1-mini."""

    def __init__(self, budget_service: BudgetService) -> None:
        self._settings = get_settings()
        self._budget = budget_service

    def _build_client(self) -> AsyncAzureOpenAI:
        if not self._settings.is_openai_configured():
            raise ServiceConfigurationError(
                "Azure OpenAI is not configured. Set valid AZURE_OPENAI_ENDPOINT and "
                "AZURE_OPENAI_API_KEY values in .env.",
                error_code="OPENAI_NOT_CONFIGURED",
            )
        return AsyncAzureOpenAI(
            azure_endpoint=self._settings.normalized_azure_openai_endpoint(),
            api_key=self._settings.azure_openai_api_key,
            api_version=self._settings.azure_openai_api_version,
        )

    @retry(
        retry=retry_if_exception(_is_transient_openai_error),
        wait=wait_random_exponential(multiplier=1, min=1, max=15),
        stop=stop_after_attempt(4),
        reraise=True,
    )
    async def _call_structured_parse(self, markdown: str):
        deployment = self._settings.azure_openai_chat_deployment
        async with self._build_client() as client:
            return await client.chat.completions.parse(
                model=deployment,
                temperature=0.0,
                max_completion_tokens=8192,
                messages=[
                    {"role": "system", "content": EOB_EXTRACTION_SYSTEM_PROMPT},
                    {
                        "role": "user",
                        "content": f"Extract the structured EOB summary and line items from:\n\n{markdown}",
                    },
                ],
                response_format=EOBExtractionLLM,
            )

    async def analyze_eob(
        self,
        *,
        user_id: uuid.UUID,
        document_id: uuid.UUID,
        markdown: str,
        correlation_id: str | None = None,
    ) -> EOBExtractionLLM:
        if not self._settings.is_openai_configured():
            raise ServiceConfigurationError(
                "Azure OpenAI is not configured. Set valid AZURE_OPENAI_ENDPOINT and "
                "AZURE_OPENAI_API_KEY values in .env.",
                error_code="OPENAI_NOT_CONFIGURED",
            )
        deployment = self._settings.azure_openai_chat_deployment
        input_tokens = count_tokens(EOB_EXTRACTION_SYSTEM_PROMPT) + count_tokens(markdown) + 64
        estimated_cost = estimate_llm_cost_micros(
            model_name=deployment,
            estimated_input_tokens=input_tokens,
            max_output_tokens=8192,
        )

        reservation = await self._budget.reserve(
            user_id=user_id,
            document_id=document_id,
            operation="eob_extraction",
            model_name=deployment,
            estimated_cost_micros=estimated_cost,
            correlation_id=correlation_id,
        )

        try:
            completion = await self._call_structured_parse(markdown)
            usage = completion.usage
            prompt_tokens = usage.prompt_tokens if usage else input_tokens
            completion_tokens = usage.completion_tokens if usage else 0
            cached_tokens = (
                getattr(usage.prompt_tokens_details, "cached_tokens", 0) or 0
                if usage and getattr(usage, "prompt_tokens_details", None)
                else 0
            )
            actual_cost = calculate_llm_cost_micros(
                model_name=deployment,
                prompt_tokens=prompt_tokens,
                completion_tokens=completion_tokens,
                cached_tokens=cached_tokens,
            )
            await self._budget.settle(
                ledger_id=reservation.ledger_id,
                actual_cost_micros=actual_cost,
                prompt_tokens=prompt_tokens,
                cached_tokens=cached_tokens,
                completion_tokens=completion_tokens,
            )

            parsed = completion.choices[0].message.parsed
            if parsed is None:
                raise RuntimeError("Model returned empty structured output during EOB extraction.")
            return reconcile_eob_extraction(parsed)
        except BaseException:
            await self._budget.refund(ledger_id=reservation.ledger_id)
            raise
