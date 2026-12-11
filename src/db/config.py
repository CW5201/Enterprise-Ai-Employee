"""PostgreSQL connection configuration (Phase 1.1).

The settings live in :class:`src.core.config_loader.DatabaseSettings` (fed by
``config/settings.yaml`` + ``POSTGRES_*`` / ``DATABASE_URL``).  This module owns
the *URL* concerns so that no other module has to know how the DSN is built:

- ``DATABASE_URL`` wins over the discrete fields;
- only PostgreSQL is accepted (no silent SQLite fallback);
- a bare ``postgres://`` DSN is normalised to the psycopg 3 driver;
- passwords are URL-encoded by SQLAlchemy and never rendered in logs.

The returned value is a :class:`sqlalchemy.engine.URL`, not a string, so a
password containing ``@`` / ``/`` / ``%`` can never corrupt the DSN.
"""

from __future__ import annotations

from sqlalchemy.engine import URL, make_url

from src.core.config_loader import DatabaseSettings, get_settings
from src.core.exceptions import ConfigError

__all__ = [
    "build_database_url",
    "build_libpq_dsn",
    "connect_args",
    "get_database_settings",
    "safe_database_url",
]

_POSTGRES_BACKENDS = frozenset({"postgresql", "postgres"})


def build_database_url(settings: DatabaseSettings) -> URL:
    """Build a validated psycopg-3 URL from *settings*.

    Raises :class:`ConfigError` for a non-PostgreSQL DSN instead of silently
    running the migration tests against SQLite or another database.
    """
    if settings.url:
        url = make_url(settings.url)
        backend = url.get_backend_name()
        if backend not in _POSTGRES_BACKENDS:
            raise ConfigError(
                "DATABASE_URL must point to PostgreSQL",
                details={"backend": backend},
            )
        if url.drivername != "postgresql+psycopg":
            url = url.set(drivername="postgresql+psycopg")
        return url

    return URL.create(
        "postgresql+psycopg",
        username=settings.user or None,
        password=settings.password or None,
        host=settings.host,
        port=settings.port,
        database=settings.name,
    )


def safe_database_url(settings: DatabaseSettings) -> str:
    """A log/report-safe DSN with the password replaced by ``***``."""
    return build_database_url(settings).render_as_string(hide_password=True)


def build_libpq_dsn(settings: DatabaseSettings) -> str:
    """A psycopg/libpq connection string (driver suffix stripped).

    Phase 4.2 hands this to ``AsyncPostgresSaver.from_conn_string``, which
    expects a libpq DSN such as ``postgresql://user:pass@host:port/db`` rather
    than a SQLAlchemy URL.  The password is URL-encoded by SQLAlchemy.
    """
    return (
        build_database_url(settings)
        .set(drivername="postgresql")
        .render_as_string(hide_password=False)
    )


def connect_args(settings: DatabaseSettings) -> dict[str, int]:
    """Driver-level connection timeout (seconds) for psycopg/libpq."""
    return {"connect_timeout": int(settings.connect_timeout_seconds)}


def get_database_settings() -> DatabaseSettings:
    """Read the ``database`` section of ``config/settings.yaml``.

    Deliberately uncached: tests flip environment variables per case, and the
    YAML read is cheap.  The engine/session singleton is cached separately in
    :mod:`src.db.database`.
    """
    return get_settings().database
