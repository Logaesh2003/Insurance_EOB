"""Centralized model pricing registry in integer micro-dollars ($1.00 = 1_000_000)."""

import math
from dataclasses import dataclass

MICROS_PER_DOLLAR = 1_000_000


@dataclass(frozen=True, slots=True)
class ModelPricing:
    """Pricing per 1M tokens in micro-dollars."""

    model_name: str
    input_micros_per_1m: int
    cached_input_micros_per_1m: int
    output_micros_per_1m: int


# Azure OpenAI Global Standard pricing (micro-dollars per 1M tokens)
MODEL_PRICING_REGISTRY: dict[str, ModelPricing] = {
    "gpt-4.1-mini": ModelPricing(
        model_name="gpt-4.1-mini",
        input_micros_per_1m=400_000,  # $0.40 / 1M input tokens
        cached_input_micros_per_1m=100_000,  # $0.10 / 1M cached input tokens
        output_micros_per_1m=1_600_000,  # $1.60 / 1M output tokens
    ),
    "text-embedding-3-small": ModelPricing(
        model_name="text-embedding-3-small",
        input_micros_per_1m=20_000,  # $0.02 / 1M input tokens
        cached_input_micros_per_1m=20_000,
        output_micros_per_1m=0,
    ),
}

# Azure Document Intelligence S0 prebuilt-layout: $10.00 per 1,000 pages = $0.01/page
DOC_INTEL_LAYOUT_MICROS_PER_PAGE = 10_000


def get_model_pricing(model_name: str) -> ModelPricing:
    """Look up pricing by deployment/model name, falling back to gpt-4.1-mini if custom named."""
    normalized = model_name.strip().lower()
    if normalized in MODEL_PRICING_REGISTRY:
        return MODEL_PRICING_REGISTRY[normalized]
    if "embedding" in normalized:
        return MODEL_PRICING_REGISTRY["text-embedding-3-small"]
    return MODEL_PRICING_REGISTRY["gpt-4.1-mini"]


def estimate_llm_cost_micros(
    model_name: str,
    estimated_input_tokens: int,
    max_output_tokens: int,
) -> int:
    """Worst-case pre-flight reservation cost (assumes 0 cached tokens and full max_output_tokens)."""
    pricing = get_model_pricing(model_name)
    input_cost = math.ceil(
        (max(0, estimated_input_tokens) * pricing.input_micros_per_1m) / 1_000_000
    )
    output_cost = math.ceil((max(0, max_output_tokens) * pricing.output_micros_per_1m) / 1_000_000)
    return max(1, input_cost + output_cost)


def calculate_llm_cost_micros(
    model_name: str,
    prompt_tokens: int,
    completion_tokens: int,
    cached_tokens: int = 0,
) -> int:
    """Actual settled cost using prompt, cached, and completion token counts."""
    pricing = get_model_pricing(model_name)
    safe_prompt = max(0, prompt_tokens)
    safe_cached = max(0, min(cached_tokens, safe_prompt))
    uncached_prompt = safe_prompt - safe_cached
    safe_completion = max(0, completion_tokens)

    uncached_cost = (uncached_prompt * pricing.input_micros_per_1m) / 1_000_000
    cached_cost = (safe_cached * pricing.cached_input_micros_per_1m) / 1_000_000
    output_cost = (safe_completion * pricing.output_micros_per_1m) / 1_000_000
    total = math.ceil(uncached_cost + cached_cost + output_cost)
    return max(0, total)


def calculate_doc_intel_cost_micros(pages: int) -> int:
    """Compute Azure Document Intelligence prebuilt-layout S0 cost in micro-dollars."""
    return max(1, max(1, pages) * DOC_INTEL_LAYOUT_MICROS_PER_PAGE)
