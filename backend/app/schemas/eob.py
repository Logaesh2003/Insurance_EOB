from typing import Literal

from pydantic import BaseModel


class BenefitAppliedItem(BaseModel):
    title: str
    description: str
    amount_saved: float | None


class OwedComponentItem(BaseModel):
    component: str
    amount: float
    explanation: str


class AlertActionItem(BaseModel):
    severity: Literal["info", "warning", "alert"]
    title: str
    description: str
    suggested_action: str


class ExtractedLineItemLLM(BaseModel):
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
    status: Literal["COVERED", "PARTIAL", "DENIED"]
    remark_code: str | None
    remark_explanation: str | None
    page_number: int


class EOBMetricsLLM(BaseModel):
    total_billed: float
    network_discount: float
    allowed_amount: float
    insurance_paid: float
    deductible_applied: float
    copay_applied: float
    coinsurance_applied: float
    patient_responsibility: float
    effective_coverage_pct: float
    total_member_savings: float
    deductible_ytd: float | None
    deductible_limit: float | None
    oop_max_ytd: float | None
    oop_max_limit: float | None


class BenefitsSummaryLLM(BaseModel):
    plain_english_summary: str
    key_benefits_applied: list[BenefitAppliedItem]
    why_you_owe_breakdown: list[OwedComponentItem]
    alerts_and_action_items: list[AlertActionItem]


class EOBExtractionLLM(BaseModel):
    """Strict JSON-schema compatible model for Azure OpenAI Structured Outputs."""

    insurer_name: str
    plan_name: str | None
    claim_number: str | None
    statement_date: str | None
    service_date_range: str | None
    provider_name: str | None
    network_status: Literal["IN_NETWORK", "OUT_OF_NETWORK", "MIXED", "UNKNOWN"]
    metrics: EOBMetricsLLM
    benefits_summary: BenefitsSummaryLLM
    line_items: list[ExtractedLineItemLLM]
