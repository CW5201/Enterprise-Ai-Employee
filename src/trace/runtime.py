"""Trace service singleton (Phase 5.2).

``TRACE_ENABLED`` is the master switch.  When off, a disabled service is
returned and no repository is created, so a deployment that does not opt in
keeps exactly its previous behaviour.  When on, ``TRACE_STORE`` selects the
durable PostgreSQL repository (requires a configured database) or the capped
in-memory repository used by the default deployment and tests.
"""

from __future__ import annotations

import logging
import threading

from src.core.config_loader import get_settings
from src.trace.repository import InMemoryTraceRepository, PostgresTraceRepository
from src.trace.service import TraceService

__all__ = ["get_trace_service", "reset_trace_runtime", "trace_enabled"]

logger = logging.getLogger("eae.trace")

_service: TraceService | None = None
_lock = threading.RLock()
_warned: set[str] = set()


def _warn_once(key: str, message: str, *args: object) -> None:
    if key in _warned:
        return
    _warned.add(key)
    logger.warning(message, *args)


def _build_service() -> TraceService:
    settings = get_settings().trace
    if not settings.enabled:
        return TraceService(None, enabled=False)
    store = (settings.store or "memory").strip().lower()
    if store == "postgres":
        if get_settings().database.configured:
            return TraceService(PostgresTraceRepository(), enabled=True)
        _warn_once(
            "unconfigured:trace_store",
            "TRACE_STORE=postgres but PostgreSQL is not configured "
            "(set POSTGRES_ENABLED=true / DATABASE_URL); "
            "falling back to the in-memory trace store",
        )
    elif store != "memory":
        _warn_once(
            "invalid:trace_store",
            "unknown TRACE_STORE=%r; falling back to the in-memory trace store "
            "(valid values: memory, postgres)",
            store,
        )
    return TraceService(
        InMemoryTraceRepository(max_records=settings.max_records),
        enabled=True,
    )


def get_trace_service() -> TraceService:
    """Return the process-wide trace service, creating it on first use."""
    global _service
    with _lock:
        if _service is None:
            _service = _build_service()
        return _service


def trace_enabled() -> bool:
    return get_trace_service().enabled


def reset_trace_runtime() -> None:
    """Forget the singleton (tests / settings changes)."""
    global _service
    with _lock:
        _service = None
        _warned.clear()
