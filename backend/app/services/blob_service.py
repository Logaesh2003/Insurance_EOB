"""Azure Blob Storage service for write-only SAS URLs, PDF validation, and cleanup."""

import contextlib
import logging
import re
from datetime import UTC, datetime, timedelta
from io import BytesIO
from urllib.parse import urlparse, urlunparse

from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from azure.storage.blob import (
    BlobSasPermissions,
    CorsRule,
    generate_blob_sas,
)
from azure.storage.blob import BlobServiceClient as SyncBlobServiceClient
from azure.storage.blob.aio import BlobServiceClient
from pypdf import PdfReader

from app.core.config import get_settings
from app.core.exceptions import ValidationAppError

logger = logging.getLogger(__name__)


def sanitize_filename(filename: str) -> str:
    base = filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1].strip()
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", base)
    if not cleaned.lower().endswith(".pdf"):
        cleaned = f"{cleaned}.pdf"
    return cleaned[:160]


def _parse_account_credentials(conn_str: str) -> tuple[str, str]:
    parts: dict[str, str] = {}
    for segment in conn_str.split(";"):
        if "=" in segment:
            key, val = segment.split("=", 1)
            parts[key.strip()] = val.strip()
    account_name = parts.get("AccountName", "")
    account_key = parts.get("AccountKey", "")
    if not account_name or not account_key:
        raise RuntimeError(
            "AZURE_STORAGE_CONNECTION_STRING must include AccountName and AccountKey"
        )
    return account_name, account_key


def validate_pdf_bytes(data: bytes, max_size_bytes: int, max_pages: int) -> int:
    """Validate PDF magic header, size limits, and page count; return page count."""
    if not data or len(data) > max_size_bytes:
        raise ValidationAppError(
            f"PDF size must be between 1 byte and {max_size_bytes // (1024 * 1024)} MB.",
            error_code="INVALID_FILE_SIZE",
        )
    if not data.lstrip().startswith(b"%PDF-"):
        raise ValidationAppError(
            "Uploaded file does not have a valid %PDF- header.",
            error_code="INVALID_PDF_MAGIC_BYTES",
        )
    try:
        reader = PdfReader(BytesIO(data), strict=False)
        page_count = len(reader.pages)
    except Exception as exc:
        raise ValidationAppError(
            "Uploaded PDF could not be parsed. Please upload a valid non-encrypted PDF.",
            error_code="CORRUPT_PDF",
        ) from exc

    if page_count <= 0:
        raise ValidationAppError("Uploaded PDF has 0 pages.", error_code="EMPTY_PDF")
    if page_count > max_pages:
        raise ValidationAppError(
            f"PDF has {page_count} pages, exceeding the {max_pages}-page limit.",
            error_code="PDF_PAGE_LIMIT_EXCEEDED",
        )
    return page_count


class BlobStorageService:
    """Async Azure Blob Storage wrapper supporting Azurite and Azure Storage."""

    def __init__(self) -> None:
        self._settings = get_settings()

    def _client(self) -> BlobServiceClient:
        return BlobServiceClient.from_connection_string(
            self._settings.azure_storage_connection_string
        )

    async def ensure_container_and_cors(self) -> None:
        """Create private blob container and configure CORS for direct browser PUTs."""
        async with self._client() as client:
            container = client.get_container_client(self._settings.azure_blob_container)
            with contextlib.suppress(ResourceExistsError):
                await container.create_container()

            if not self._settings.azure_storage_configure_cors:
                return
            cors_origins = self._settings.cors_origin_list
            if not cors_origins:
                return
            cors_rule = CorsRule(
                allowed_origins=cors_origins,
                allowed_methods=["PUT", "OPTIONS", "GET", "HEAD"],
                allowed_headers=[
                    "content-type",
                    "x-ms-blob-type",
                    "x-ms-version",
                    "x-ms-date",
                    "x-ms-meta-*",
                ],
                exposed_headers=["etag", "x-ms-request-id"],
                max_age_in_seconds=3600,
            )
            try:
                await client.set_service_properties(cors=[cors_rule])
            except Exception:
                logger.warning("Could not configure Blob CORS; configure browser upload origins in Azure", exc_info=True)

    def generate_write_sas_url(self, blob_name: str) -> tuple[str, datetime]:
        """Generate a 5-minute write-only SAS URL (sp=cw) scoped to a single blob."""
        account_name, account_key = _parse_account_credentials(
            self._settings.azure_storage_connection_string
        )
        now = datetime.now(UTC)
        expiry = now + timedelta(minutes=self._settings.sas_upload_expiry_minutes)
        sas_token = generate_blob_sas(
            account_name=account_name,
            container_name=self._settings.azure_blob_container,
            blob_name=blob_name,
            account_key=account_key,
            permission=BlobSasPermissions(create=True, write=True),
            start=now - timedelta(minutes=1),
            expiry=expiry,
            content_type="application/pdf",
            protocol="https" if "DefaultEndpointsProtocol=https" in self._settings.azure_storage_connection_string else "https,http",
        )

        # Build base URL from sync SDK client to avoid unawaited async close() coroutines
        with SyncBlobServiceClient.from_connection_string(
            self._settings.azure_storage_connection_string
        ) as sync_client:
            blob_url = sync_client.get_blob_client(
                container=self._settings.azure_blob_container,
                blob=blob_name,
            ).url

        if self._settings.azure_storage_public_blob_endpoint:
            pub = urlparse(self._settings.azure_storage_public_blob_endpoint)
            orig = urlparse(blob_url)
            if orig.scheme == "https" and (pub.scheme != "https" or pub.netloc != orig.netloc):
                raise ValueError("Clear AZURE_STORAGE_PUBLIC_BLOB_ENDPOINT when using Azure Storage")
            # Preserve path (/devstoreaccount1/container/blob or /container/blob)
            blob_url = urlunparse((pub.scheme, pub.netloc, orig.path, "", "", ""))

        return f"{blob_url}?{sas_token}", expiry

    async def download_blob(self, blob_name: str) -> tuple[bytes, str | None]:
        """Download blob bytes and return (content, etag)."""
        async with self._client() as client:
            blob_client = client.get_blob_client(
                container=self._settings.azure_blob_container,
                blob=blob_name,
            )
            try:
                props = await blob_client.get_blob_properties()
                downloader = await blob_client.download_blob()
                data = await downloader.readall()
            except ResourceNotFoundError as exc:
                raise ValidationAppError(
                    "Uploaded PDF not found in storage. Please re-upload the file.",
                    error_code="BLOB_NOT_FOUND",
                ) from exc
            etag = props.etag.strip('"') if props.etag else None
            return data, etag

    async def delete_blob(self, blob_name: str) -> None:
        """Delete a blob if it exists."""
        async with self._client() as client:
            blob_client = client.get_blob_client(
                container=self._settings.azure_blob_container,
                blob=blob_name,
            )
            with contextlib.suppress(ResourceNotFoundError):
                await blob_client.delete_blob(delete_snapshots="include")
