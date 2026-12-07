"""PostgreSQL engine / session lifecycle (Phase 1.1).

Responsibilities:

- one lazily-created engine per process (connection pool, pre-ping, recycle,
  bounded connect timeout);
- one session factory with ``autoflush=False`` / ``expire_on_commit=False``;
- :meth:`Database.session_scope` — the only sanctioned transaction boundary:
  commit on success, rollback on any exception, always close;
- :meth:`Database.health_check` — ``SELECT 1`` with latency, safe errors and
  an explicit ``not configured`` state;
- module-level singleton helpers so future repositories share the same engine.

Nothing here connects at import time, so a missing/down PostgreSQL never
prevents the API from booting or the existing DuckDB / Milvus / LLM checks from
running.  ``reset_database()`` exists for tests and for graceful shutdown.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import create_engine, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from src.core.config_loader import DatabaseSettings
from src.core.exceptions import ConfigError, DatabaseError
from src.db.config import build_database_url, connect_args, get_database_settings

__all__ = [
    "Database",
    "database_health",
    "get_database",
    "reset_database",
    "session_scope",
]


def _password_candidates(settings: DatabaseSettings) -> set[str]:
    """Every password that could appear in a rendered DSN / driver error.

    Covers both the discrete ``POSTGRES_PASSWORD`` field and a password
    embedded in a ``DATABASE_URL`` override.
    """
    candidates: set[str] = set()
    if settings.password:
        candidates.add(settings.password)
    try:
        url_password = build_database_url(settings).password
    except Exception:  # noqa: BLE001 - malformed DSN is reported elsewhere
        url_password = None
    if url_password:
        candidates.add(url_password)
    return candidates


def _safe_error(exc: BaseException, settings: DatabaseSettings) -> str:
    """Render an exception without ever leaking the configured password."""
    message = f"{type(exc).__name__}: {exc}"
    for secret in _password_candidates(settings):
        message = message.replace(secret, "***")
    return message.replace("\n", " ")[:500]


class Database:
    """A PostgreSQL engine + session factory pair."""

    def __init__(self, settings: DatabaseSettings) -> None:
        self.settings = settings
        self._engine = self._create_engine()
        self._session_factory = sessionmaker(
            bind=self._engine,
            autoflush=False,
            expire_on_commit=False,
        )

    def _create_engine(self) -> Engine:
        try:
            url = build_database_url(self.settings)
        except ConfigError:
            raise
        try:
            return create_engine(
                url,
                pool_pre_ping=self.settings.pool_pre_ping,
                pool_size=self.settings.pool_size,
                max_overflow=self.settings.max_overflow,
                pool_timeout=self.settings.pool_timeout_seconds,
                pool_recycle=self.settings.pool_recycle_seconds,
                echo=self.settings.echo,
                connect_args=connect_args(self.settings),
            )
        except Exception as exc:  # noqa: BLE001 - normalise to our error type
            raise DatabaseError(
                "could not create the PostgreSQL engine",
                details={"error": _safe_error(exc, self.settings)},
            ) from exc

    @property
    def engine(self) -> Engine:
        return self._engine

    @property
    def session_factory(self) -> sessionmaker[Session]:
        return self._session_factory

    def session(self) -> Session:
        """Create a new Session owned by the caller."""
        return self._session_factory()

    @contextmanager
    def session_scope(self) -> Iterator[Session]:
        """Transactional boundary: commit, or rollback on any exception."""
        session = self.session()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    @property
    def database_name(self) -> str:
        """The database actually targeted (honours a ``DATABASE_URL`` override)."""
        return self._engine.url.database or self.settings.name

    def health_check(self) -> dict[str, Any]:
        """Probe PostgreSQL with ``SELECT 1``; never raises."""
        if not self.settings.configured:
            return {
                "ok": False,
                "configured": False,
                "status": "not_configured",
                "latency_ms": 0.0,
                "database": self.database_name,
            }

        started = time.perf_counter()
        try:
            with self._engine.connect() as connection:
                value = connection.execute(text("SELECT 1")).scalar_one()
            latency = round((time.perf_counter() - started) * 1000.0, 2)
            return {
                "ok": value == 1,
                "configured": True,
                "status": "ok" if value == 1 else "error",
                "latency_ms": latency,
                "driver": self._engine.dialect.driver,
                "database": self.database_name,
            }
        except Exception as exc:  # noqa: BLE001 - health must report, not raise
            latency = round((time.perf_counter() - started) * 1000.0, 2)
            return {
                "ok": False,
                "configured": True,
                "status": "error",
                "latency_ms": latency,
                "database": self.database_name,
                "error": _safe_error(exc, self.settings),
            }

    def dispose(self) -> None:
        """Close every pooled connection (call on shutdown / in tests)."""
        self._engine.dispose()


_database: Database | None = None
_lock = threading.RLock()


def get_database(settings: DatabaseSettings | None = None) -> Database:
    """Return the process-wide Database, creating it on first use."""
    global _database
    with _lock:
        if (
            _database is None
            or (settings is not None and _database.settings != settings)
        ):
            if _database is not None:
                _database.dispose()
            _database = Database(settings or get_database_settings())
        return _database


def reset_database() -> None:
    """Dispose and forget the singleton (tests / graceful shutdown)."""
    global _database
    with _lock:
        if _database is not None:
            _database.dispose()
            _database = None


@contextmanager
def session_scope() -> Iterator[Session]:
    """Module-level transactional scope backed by the shared Database."""
    with get_database().session_scope() as session:
        yield session


def _configured_database_name(settings: DatabaseSettings) -> str:
    try:
        return build_database_url(settings).database or settings.name
    except Exception:  # noqa: BLE001
        return settings.name


def database_health(settings: DatabaseSettings | None = None) -> dict[str, Any]:
    """Health summary for ``/health``; never raises, never connects if disabled."""
    settings = settings or get_database_settings()
    if not settings.configured:
        return {
            "ok": False,
            "configured": False,
            "status": "not_configured",
            "latency_ms": 0.0,
            "database": _configured_database_name(settings),
        }
    try:
        return get_database(settings).health_check()
    except Exception as exc:  # noqa: BLE001 - treat setup failure as offline
        return {
            "ok": False,
            "configured": True,
            "status": "error",
            "latency_ms": 0.0,
            "database": _configured_database_name(settings),
            "error": _safe_error(exc, settings),
        }
