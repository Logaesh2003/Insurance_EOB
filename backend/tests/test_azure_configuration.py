import ssl
from urllib.parse import parse_qs, urlparse

import pytest

from app.core.config import Settings
from app.db.connection import database_connection_options
from app.services.blob_service import BlobStorageService
from app.services.queue_service import QueueService


def test_azure_postgres_defaults_to_verified_tls():
    settings = Settings(_env_file=None, database_url="postgresql://user:p%40ss@demo.postgres.database.azure.com/db")
    url, args = database_connection_options(settings)
    assert url.drivername == "postgresql+asyncpg"
    assert url.password == "p@ss"
    assert isinstance(args["ssl"], ssl.SSLContext)
    assert args["ssl"].check_hostname
    assert args["ssl"].verify_mode == ssl.CERT_REQUIRED


def test_libpq_ssl_query_is_translated_for_asyncpg():
    settings = Settings(_env_file=None, database_url="postgresql+asyncpg://user:pass@demo.postgres.database.azure.com/db?sslmode=verify-full")
    url, args = database_connection_options(settings)
    assert "sslmode" not in url.query
    assert args["ssl"].check_hostname


def test_local_postgres_and_sqlite_are_supported():
    settings = Settings(_env_file=None, database_url="postgresql+asyncpg://postgres:postgres@localhost/db", db_ssl_mode="disable")
    _, args = database_connection_options(settings)
    assert args == {"ssl": "disable"}
    settings.database_url = "sqlite+aiosqlite:///:memory:"
    assert database_connection_options(settings)[1] == {}


def test_azure_postgres_rejects_disabled_tls():
    settings = Settings(_env_file=None, database_url="postgresql://user:pass@demo.postgres.database.azure.com/db?sslmode=disable")
    with pytest.raises(ValueError, match="requires TLS"):
        database_connection_options(settings)


def test_cloud_blob_sas_uses_cloud_host_and_https():
    service = BlobStorageService()
    service._settings = Settings(
        _env_file=None,
        azure_storage_connection_string="DefaultEndpointsProtocol=https;AccountName=example;AccountKey=" + "YQ==" + ";EndpointSuffix=core.windows.net",
        azure_storage_public_blob_endpoint=None,
    )
    url, _ = service.generate_write_sas_url("user/doc/example.pdf")
    parsed = urlparse(url)
    assert parsed.netloc == "example.blob.core.windows.net"
    assert parsed.path == "/eob-pdfs/user/doc/example.pdf"
    assert parse_qs(parsed.query)["sp"] == ["cw"]
    assert parse_qs(parsed.query)["spr"] == ["https"]
    service._settings.azure_storage_public_blob_endpoint = "http://localhost:10000/devstoreaccount1"
    with pytest.raises(ValueError, match="Clear AZURE_STORAGE_PUBLIC_BLOB_ENDPOINT"):
        service.generate_write_sas_url("user/doc/example.pdf")


@pytest.mark.asyncio
async def test_queue_receive_only_claims_one_page(monkeypatch):
    class Pager:
        async def by_page(self):
            async def page():
                for item in range(3):
                    yield item
            yield page()
            raise AssertionError("Must not claim another page while workers are busy")

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            pass

        def receive_messages(self, **kwargs):
            assert kwargs["messages_per_page"] == 3
            return Pager()

    service = QueueService()
    monkeypatch.setattr(service, "_queue_client", lambda _: Client())
    assert await service.receive_messages(max_messages=3) == [0, 1, 2]
