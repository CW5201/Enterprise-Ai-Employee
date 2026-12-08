"""Repository factory for Task / Report / Audit persistence (Phase 1.2 / 1.4).

The route layer calls :func:`get_task_repository`, :func:`get_report_repository`
and :func:`get_audit_repository`.  ``None`` means "use the in-memory store
only" — that is the default and requires no PostgreSQL.  A ``postgres`` backend
is returned only when the switch is explicitly enabled *and* a database is
configured.
"""

from __future__ import annotations

import logging

from src.core.config_loader import Settings, get_settings
from src.db.repositories.audit_repository import (
    AuditRepository,
    PostgresAuditRepository,
)
from src.db.repositories.report_repository import (
    PostgresReportRepository,
    ReportRepository,
)
from src.db.repositories.task_repository import (
    PostgresTaskRepository,
    TaskRepository,
)

__all__ = [
    "AuditRepository",
    "PostgresAuditRepository",
    "PostgresReportRepository",
    "PostgresTaskRepository",
    "ReportRepository",
    "TaskRepository",
    "get_audit_repository",
    "get_report_repository",
    "get_task_repository",
]

logger = logging.getLogger("eae.db.repositories")

_warned: set[str] = set()


def _warn_once(key: str, message: str, *args: object) -> None:
    if key in _warned:
        return
    _warned.add(key)
    logger.warning(message, *args)


def _postgres_enabled(
    backend: str,
    *,
    setting_name: str,
    settings: Settings,
) -> bool:
    if backend == "memory":
        return False
    if backend != "postgres":
        _warn_once(
            f"invalid:{setting_name}",
            "unknown %s=%r; falling back to the in-memory store "
            "(valid values: memory, postgres)",
            setting_name,
            backend,
        )
        return False
    if not settings.database.configured:
        _warn_once(
            f"unconfigured:{setting_name}",
            "%s=postgres but PostgreSQL is not configured "
            "(set POSTGRES_ENABLED=true / DATABASE_URL); "
            "falling back to the in-memory store",
            setting_name,
        )
        return False
    return True


def get_task_repository() -> TaskRepository | None:
    """Return the configured task repository, or ``None`` for memory-only."""
    settings = get_settings()
    if not _postgres_enabled(
        settings.persistence.task_store,
        setting_name="task_store",
        settings=settings,
    ):
        return None
    return PostgresTaskRepository()


def get_report_repository() -> ReportRepository | None:
    """Return the configured report repository, or ``None`` for memory-only."""
    settings = get_settings()
    if not _postgres_enabled(
        settings.persistence.report_store,
        setting_name="report_store",
        settings=settings,
    ):
        return None
    return PostgresReportRepository()


def get_audit_repository() -> AuditRepository | None:
    """Return the configured audit repository, or ``None`` for memory-only."""
    settings = get_settings()
    if not _postgres_enabled(
        settings.persistence.audit_store,
        setting_name="audit_store",
        settings=settings,
    ):
        return None
    return PostgresAuditRepository()
