"""Shared asyncpg connection options for the API, worker, and Alembic."""

import ssl

from sqlalchemy.engine import URL, make_url

from app.core.config import Settings


def database_connection_options(settings: Settings) -> tuple[URL, dict]:
    url = make_url(settings.database_url)
    if url.get_backend_name() != "postgresql":
        return url, {}
    url = url.set(drivername="postgresql+asyncpg")
    # asyncpg does not accept libpq's sslmode/sslrootcert keyword arguments.
    mode = url.query.get("sslmode") or url.query.get("ssl") or settings.db_ssl_mode
    root_cert = url.query.get("sslrootcert") or settings.db_ssl_root_cert
    url = url.difference_update_query(["sslmode", "ssl", "sslrootcert"])
    azure_host = (url.host or "").lower().endswith(".postgres.database.azure.com")
    if mode == "auto":
        mode = "verify-full" if azure_host else "disable"
    if azure_host and mode == "disable":
        raise ValueError("Azure PostgreSQL requires TLS; use DB_SSL_MODE=verify-full")
    if mode == "verify-full":
        context = ssl.create_default_context(cafile=root_cert or None)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        return url, {"ssl": context}
    if mode in ("disable", "require", "verify-ca", "prefer", "allow"):
        return url, {"ssl": mode}
    raise ValueError("Unsupported PostgreSQL SSL mode")
