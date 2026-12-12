"""Integration helpers between the model gateway and the trace store.

The gateway writes every call to a :class:`~src.core.model_gateway.UsageLedger`.
Adding a sink to that ledger is enough to persist the call without changing any
node or provider code.  The legacy single-backend path does not produce a
``Usage`` object, so :func:`estimated_usage` provides a best-effort record from
the prompt / completion text (tokens are estimates and flagged as such).
"""

from __future__ import annotations

import logging
from typing import Any

from src.core.model_gateway import Usage, _estimate_tokens
from src.trace.runtime import get_trace_service, trace_enabled

__all__ = [
    "attach_usage_sink",
    "estimated_usage",
    "record_usage",
    "trace_usage_sink",
]

logger = logging.getLogger("eae.trace")


def record_usage(usage: Usage) -> None:
    """Persist one usage record; never raises into the caller."""
    try:
        get_trace_service().record_model_usage(usage)
    except Exception:  # noqa: BLE001 - tracing is best-effort
        logger.warning("could not persist model usage", exc_info=True)


def trace_usage_sink(usage: Usage) -> None:
    """``UsageLedger`` sink entry point."""
    if not trace_enabled():
        return
    record_usage(usage)


def attach_usage_sink(gateway: Any) -> None:
    """Attach the trace sink to a gateway's ledger (idempotent)."""
    ledger = getattr(gateway, "ledger", None)
    setter = getattr(ledger, "set_sink", None)
    if callable(setter):
        setter(trace_usage_sink)


def estimated_usage(
    *,
    system: str,
    user: str,
    output: str,
    model: str,
    provider: str,
    latency_ms: float,
    node: str | None = None,
    attempts: int = 1,
    offline: bool = False,
) -> Usage:
    """Build an estimated usage record for the legacy backend path."""
    prompt_tokens = _estimate_tokens(system) + _estimate_tokens(user)
    completion_tokens = _estimate_tokens(output)
    return Usage(
        task=None,
        model=str(model or "legacy"),
        provider=str(provider or "legacy"),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=prompt_tokens + completion_tokens,
        cost_usd=0.0,
        latency_ms=latency_ms,
        attempts=attempts,
        node=node,
        offline=offline,
        estimated_tokens=True,
    )
