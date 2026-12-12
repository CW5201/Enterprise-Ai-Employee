"""Observability - structured logging, tracing and latency metrics.

Phase 1 provides the minimum the pipeline needs:

- :func:`observe` - a context manager / decorator that times a named stage
  and stores the latency in the current task's latency table.
- :func:`get_task_latencies` / :func:`set_task_latencies` - the per-task
  latency store (a ``contextvars``-based registry so each graph run has
  its own table).

Stage names used by Phase 1: ``intent``, ``routing``, ``sql_exec``,
``rag_retrieval``, ``answer_generation``, ``llm_chat``.
"""

from __future__ import annotations

import contextlib
import contextvars
import logging
import time
from typing import Any

logger = logging.getLogger("eae.observability")

_latencies_var: contextvars.ContextVar[dict[str, float] | None] = contextvars.ContextVar(
    "eae_task_latencies", default=None
)


def set_task_latencies(table: dict[str, float]) -> None:
    """Bind a latency table to the current task/trace (call at graph entry)."""
    _latencies_var.set(table)


@contextlib.contextmanager
def observe(stage: str) -> Any:
    """Time ``with observe('intent') as t: ...`` and record it.

    Yields nothing previously; the elapsed seconds are written to the bound
    latency table.  Phase 5.2 additionally binds the stage as the current trace
    node (so model calls are attributed to it) and, when tracing is enabled,
    appends one ``stage`` task event to preserve node order.
    """
    start = time.perf_counter()
    logger.debug("stage=%s start", stage)
    status = "ok"
    try:
        from src.trace.context import node_scope
        from src.trace.runtime import get_trace_service

        service = get_trace_service()
        scope_fn: Any = node_scope
    except Exception:  # noqa: BLE001 - observability must never break a stage
        service = None
        scope_fn = None

    try:
        if scope_fn is not None:
            with scope_fn(stage):
                yield
        else:
            yield
    except BaseException:
        status = "error"
        raise
    finally:
        elapsed_ms = (time.perf_counter() - start) * 1000.0
        table = _latencies_var.get()
        if table is not None:
            table[stage] = table.get(stage, 0.0) + elapsed_ms
            logger.debug("stage=%s elapsed_ms=%.2f", stage, elapsed_ms)
        if service is not None and service.enabled:
            try:
                service.record_event(
                    "stage",
                    status=status,
                    node=stage,
                    data={"latency_ms": round(elapsed_ms, 3)},
                )
            except Exception:  # noqa: BLE001 - tracing is best-effort
                logger.debug("stage trace event failed", exc_info=True)


def get_task_latencies() -> dict[str, float]:
    table = _latencies_var.get()
    return dict(table) if table is not None else {}


def observe_stage(stage: str, func: Any, *args: Any, **kwargs: Any) -> Any:
    """Functional helper: ``result = observe_stage('sql_exec', tool.run, sql)``."""
    with observe(stage):
        return func(*args, **kwargs)


__all__ = [
    "get_task_latencies",
    "observe",
    "observe_stage",
    "set_task_latencies",
]
