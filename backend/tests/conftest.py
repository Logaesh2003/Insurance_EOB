import os
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from pypdf import PdfWriter

from app.api.v1.documents import get_blob_service, get_queue_service
from app.core.config import get_settings
from app.db.base import Base
from app.db.session import get_session_factory, reset_engine
from app.main import create_app
from app.services.blob_service import BlobStorageService


def make_valid_pdf_bytes(num_pages: int = 2) -> bytes:
    """Create a real in-memory PDF with the requested page count."""
    import io

    writer = PdfWriter()
    for _ in range(num_pages):
        writer.add_blank_page(width=612, height=792)
    buf = io.BytesIO()
    writer.write(buf)
    return buf.getvalue()


class FakeBlobStorageService(BlobStorageService):
    """In-memory Azure Blob Storage double for automated tests."""

    def __init__(self) -> None:
        self.blobs: dict[str, bytes] = {}
        self.etags: dict[str, str] = {}

    async def ensure_container_and_cors(self) -> None:
        return None

    def generate_write_sas_url(self, blob_name: str) -> tuple[str, datetime]:
        exp = datetime.now(UTC) + timedelta(minutes=5)
        return f"https://fakeblob.local/eob-pdfs/{blob_name}?sp=cw&sig=test", exp

    def put_blob_sync(self, blob_name: str, data: bytes) -> None:
        self.blobs[blob_name] = data
        self.etags[blob_name] = f"etag-{uuid.uuid4().hex[:8]}"

    async def download_blob(self, blob_name: str) -> tuple[bytes, str | None]:
        if blob_name not in self.blobs:
            from app.core.exceptions import ValidationAppError

            raise ValidationAppError("Blob not found", error_code="BLOB_NOT_FOUND")
        return self.blobs[blob_name], self.etags.get(blob_name)

    async def delete_blob(self, blob_name: str) -> None:
        self.blobs.pop(blob_name, None)
        self.etags.pop(blob_name, None)


class FakeQueueService:
    """In-memory Azure Storage Queue double for automated tests."""

    def __init__(self) -> None:
        self.enqueued: list[dict] = []
        self.poison: list[dict] = []

    async def ensure_queues(self) -> None:
        return None

    async def enqueue_processing_job(
        self,
        *,
        document_id: str,
        user_id: str,
        blob_name: str,
        etag: str | None,
        correlation_id: str,
    ) -> None:
        self.enqueued.append(
            {
                "document_id": document_id,
                "user_id": user_id,
                "blob_name": blob_name,
                "etag": etag,
                "correlation_id": correlation_id,
            }
        )

    async def send_to_poison_queue(self, raw_content: str, error_reason: str) -> None:
        self.poison.append({"raw_content": raw_content, "error_reason": error_reason})


@pytest_asyncio.fixture
async def test_db(tmp_path: Path):
    db_file = tmp_path / "clarity_test.db"
    os.environ["ENVIRONMENT"] = "test"
    os.environ["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    os.environ["JWT_SECRET_KEY"] = "test-secret-key-at-least-32-bytes-long-12345"
    os.environ["RATE_LIMIT_AUTH_PER_MIN"] = "100"
    os.environ["RATE_LIMIT_UPLOAD_PER_MIN"] = "100"
    os.environ["RATE_LIMIT_CHAT_PER_MIN"] = "100"
    get_settings.cache_clear()
    reset_engine()

    from app.db.session import get_engine

    engine = get_engine()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = get_session_factory()
    yield factory

    await engine.dispose()
    reset_engine()
    get_settings.cache_clear()


@pytest.fixture
def fake_blob() -> FakeBlobStorageService:
    return FakeBlobStorageService()


@pytest.fixture
def fake_queue() -> FakeQueueService:
    return FakeQueueService()


@pytest_asyncio.fixture
async def client(
    test_db,
    fake_blob: FakeBlobStorageService,
    fake_queue: FakeQueueService,
) -> AsyncGenerator[AsyncClient, None]:
    app = create_app()
    app.dependency_overrides[get_blob_service] = lambda: fake_blob
    app.dependency_overrides[get_queue_service] = lambda: fake_queue

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as ac:
        yield ac
