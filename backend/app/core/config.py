from functools import lru_cache
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, computed_field
from pydantic_settings import BaseSettings, SettingsConfigDict

_ROOT_ENV = Path(__file__).resolve().parents[3] / ".env"


class Settings(BaseSettings):
    """Application settings loaded from environment variables."""

    model_config = SettingsConfigDict(
        env_file=(".env", str(_ROOT_ENV)),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "ClarityEOB API"
    environment: Literal["development", "staging", "production", "test"] = "development"
    debug: bool = False
    log_level: str = "INFO"

    # Database (Azure Database for PostgreSQL Flexible Server B1ms / local pgvector)
    database_url: str = Field(
        default="postgresql+asyncpg://postgres:postgres@localhost:5432/clarity_eob"
    )
    db_pool_size: int = 5
    db_max_overflow: int = 5
    db_pool_recycle: int = 1800
    db_ssl_mode: Literal["auto", "disable", "require", "verify-full"] = "auto"
    db_ssl_root_cert: str | None = None

    # Security / Auth
    jwt_secret_key: str = Field(default="dev-only-change-me-32-plus-bytes-secret-key-for-hs256")
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    cookie_domain: str | None = None

    # CORS
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # Azure Storage (Blob + Queue; Azurite in local dev)
    azure_storage_connection_string: str = (
        "DefaultEndpointsProtocol=http;"
        "AccountName=devstoreaccount1;"
        "AccountKey=Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw==;"
        "BlobEndpoint=http://127.0.0.1:10000/devstoreaccount1;"
        "QueueEndpoint=http://127.0.0.1:10001/devstoreaccount1;"
    )
    # Optional public blob endpoint override for browser direct PUT when API runs inside Docker
    # while browser runs on host (e.g. http://localhost:10000/devstoreaccount1)
    azure_storage_public_blob_endpoint: str | None = None
    azure_storage_configure_cors: bool = True
    azure_blob_container: str = "eob-pdfs"
    azure_storage_queue_name: str = "eob-processing-queue"
    azure_storage_poison_queue_name: str = "eob-processing-poison"
    sas_upload_expiry_minutes: int = 5

    # Azure Document Intelligence (S0 tier recommended; never F0)
    azure_doc_intel_endpoint: str = ""
    azure_doc_intel_api_key: str = ""

    # Azure OpenAI / Azure AI Foundry (eastus2 / swedencentral Global Standard)
    azure_openai_endpoint: str = ""
    azure_openai_api_key: str = ""
    azure_openai_api_version: str = "2024-10-21"
    azure_openai_chat_deployment: str = "gpt-4.1-mini"
    azure_openai_embedding_deployment: str = "text-embedding-3-small"

    # Quotas & Limits
    max_documents_per_user: int = 3
    max_ai_budget_micros: int = 20_000_000  # $20.00 in micro-dollars ($1.00 = 1_000_000)
    max_file_size_bytes: int = 15 * 1024 * 1024  # 15 MB
    max_pdf_pages: int = 40
    initiated_upload_ttl_minutes: int = 15
    idempotency_ttl_hours: int = 24

    # Worker settings
    worker_concurrency: int = 3
    worker_lease_minutes: int = 5
    worker_poll_interval_seconds: float = 2.0
    worker_max_dequeue_count: int = 3
    cleanup_interval_seconds: float = 60.0

    # Rate limits (requests per 60s window)
    rate_limit_auth_per_min: int = 5
    rate_limit_chat_per_min: int = 10
    rate_limit_upload_per_min: int = 5

    @computed_field  # type: ignore[prop-decorator]
    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @staticmethod
    def _is_real_endpoint(val: str) -> bool:
        cleaned = (val or "").strip()
        return (
            cleaned.startswith(("http://", "https://"))
            and "<" not in cleaned
            and ">" not in cleaned
            and "your-" not in cleaned.lower()
        )

    @staticmethod
    def _is_real_key(val: str) -> bool:
        cleaned = (val or "").strip()
        return bool(cleaned) and "<" not in cleaned and ">" not in cleaned

    def is_doc_intel_configured(self) -> bool:
        return self._is_real_endpoint(self.azure_doc_intel_endpoint) and self._is_real_key(
            self.azure_doc_intel_api_key
        )

    def normalized_azure_openai_endpoint(self) -> str:
        """Normalize any pasted Azure AI / OpenAI URL (e.g. /openai/v1/responses) to scheme://host."""
        raw = (self.azure_openai_endpoint or "").strip()
        if not raw:
            return ""
        parsed = urlparse(raw)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}"
        return raw.rstrip("/")

    def is_openai_configured(self) -> bool:
        return self._is_real_endpoint(self.normalized_azure_openai_endpoint()) and self._is_real_key(
            self.azure_openai_api_key
        )

    def missing_azure_ai_settings(self) -> list[str]:
        missing: list[str] = []
        if not self._is_real_endpoint(self.azure_doc_intel_endpoint):
            missing.append("AZURE_DOC_INTEL_ENDPOINT")
        if not self._is_real_key(self.azure_doc_intel_api_key):
            missing.append("AZURE_DOC_INTEL_API_KEY")
        if not self._is_real_endpoint(self.azure_openai_endpoint):
            missing.append("AZURE_OPENAI_ENDPOINT")
        if not self._is_real_key(self.azure_openai_api_key):
            missing.append("AZURE_OPENAI_API_KEY")
        return missing

    def missing_azure_doc_intel_settings(self) -> list[str]:
        missing: list[str] = []
        if not self._is_real_endpoint(self.azure_doc_intel_endpoint):
            missing.append("AZURE_DOC_INTEL_ENDPOINT")
        if not self._is_real_key(self.azure_doc_intel_api_key):
            missing.append("AZURE_DOC_INTEL_API_KEY")
        return missing


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
