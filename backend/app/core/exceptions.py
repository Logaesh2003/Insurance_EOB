from typing import Any


class AppError(Exception):
    """Base structured application error mapped to clean JSON HTTP responses."""

    def __init__(
        self,
        status_code: int,
        error_code: str,
        message: str,
        details: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.details = details or {}
        self.headers = headers or {}


class AuthenticationError(AppError):
    def __init__(self, message: str = "Invalid credentials", error_code: str = "UNAUTHORIZED"):
        super().__init__(status_code=401, error_code=error_code, message=message)


class DocumentQuotaExceededError(AppError):
    def __init__(self, used: int, limit: int):
        super().__init__(
            status_code=403,
            error_code="DOCUMENT_QUOTA_EXCEEDED",
            message=f"Free-tier upload limit reached ({used}/{limit} documents used).",
            details={"used": used, "limit": limit},
        )


class AIBudgetExceededError(AppError):
    def __init__(self, remaining_micros: int, cap_micros: int):
        remaining_dollars = remaining_micros / 1_000_000
        cap_dollars = cap_micros / 1_000_000
        super().__init__(
            status_code=402,
            error_code="AI_BUDGET_EXCEEDED",
            message=(
                f"AI budget limit (${cap_dollars:.2f}) reached. "
                f"Remaining balance: ${remaining_dollars:.4f}."
            ),
            details={
                "remaining_micros": remaining_micros,
                "remaining_dollars": round(remaining_dollars, 4),
                "cap_micros": cap_micros,
            },
        )


class IdempotencyConflictError(AppError):
    def __init__(self, message: str = "Idempotency-Key reused with a different request payload."):
        super().__init__(status_code=409, error_code="IDEMPOTENCY_CONFLICT", message=message)


class RateLimitExceededError(AppError):
    def __init__(self, retry_after_seconds: int):
        super().__init__(
            status_code=429,
            error_code="RATE_LIMIT_EXCEEDED",
            message=f"Too many requests. Retry after {retry_after_seconds} seconds.",
            details={"retry_after_seconds": retry_after_seconds},
            headers={"Retry-After": str(retry_after_seconds)},
        )


class NotFoundError(AppError):
    def __init__(self, message: str = "Resource not found."):
        super().__init__(status_code=404, error_code="NOT_FOUND", message=message)


class ValidationAppError(AppError):
    def __init__(self, message: str, error_code: str = "VALIDATION_ERROR"):
        super().__init__(status_code=422, error_code=error_code, message=message)


class ServiceConfigurationError(AppError):
    """Raised when required external Azure credentials are missing or still placeholders."""

    def __init__(self, message: str, error_code: str = "AZURE_AI_NOT_CONFIGURED"):
        super().__init__(status_code=503, error_code=error_code, message=message)

