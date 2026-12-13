"""Trace recording + query service (Phase 5.2).

The service is deliberately small and dependency-light:

- recording methods never raise into business code (the runtime sink wraps them,
  and :meth:`TraceService._safe` guards each write);
- the current :class:`~src.trace.context.TraceContext` supplies ``request_id`` /
  task / department when a caller does not pass them explicitly;
- query methods return plain dicts so the API route can project them.

When tracing is disabled the service keeps ``enabled=False`` and every method is
a no-op (queries return empty data), so enabling the feature is purely additive.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from src.core.pii_redaction import redact_text, redact_value
from src.trace.context import get_trace_context
from src.trace.repository import TraceRepository, empty_cost_summary

__all__ = ["TraceService"]

logger = logging.getLogger("eae.trace")

_MAX_REQUEST_ID = 128
_MAX_TASK = 200
_MAX_NODE = 128


def _iso_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clip(value: Any, limit: int) -> str | None:
    if value is None:
        return None
    text = str(value)
    return text[:limit]


def _clip_redacted(value: Any, limit: int) -> str | None:
    """Clip and mask PII (task text / error text can carry identifiers)."""
    if value is None:
        return None
    return redact_text(str(value))[:limit]


class TraceService:
    """Record and query model calls, tool invocations and task events."""

    def __init__(
        self,
        repository: TraceRepository | None = None,
        *,
        enabled: bool = True,
    ) -> None:
        self._repository = repository
        self._enabled = bool(enabled and repository is not None)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def repository(self) -> TraceRepository | None:
        return self._repository

    # -- recording ----------------------------------------------------------

    def _safe(self, action: str, fn: Any, *args: Any, **kwargs: Any) -> Any:
        if not self._enabled or self._repository is None:
            return None
        try:
            return fn(*args, **kwargs)
        except Exception:  # noqa: BLE001 - tracing must never break a task
            logger.warning("trace %s failed", action, exc_info=True)
            return None

    def record_model_usage(self, usage: Any) -> dict[str, Any] | None:
        """Persist one ``model_gateway.Usage`` (or duck-typed equivalent)."""
        if not self._enabled or self._repository is None:
            return None
        context = get_trace_context()
        task = getattr(usage, "task", None) or context.task
        record = {
            "id": str(uuid.uuid4()),
            "department_id": context.department_id,
            "request_id": _clip(context.request_id, _MAX_REQUEST_ID) or "",
            "task": _clip_redacted(task, _MAX_TASK),
            "node": _clip(getattr(usage, "node", None), _MAX_NODE),
            "model": _clip(getattr(usage, "model", None), 128) or "",
            "provider": _clip(getattr(usage, "provider", None), 64) or "",
            "prompt_tokens": int(getattr(usage, "prompt_tokens", 0) or 0),
            "completion_tokens": int(
                getattr(usage, "completion_tokens", 0) or 0
            ),
            "total_tokens": int(getattr(usage, "total_tokens", 0) or 0),
            "cost_usd": float(getattr(usage, "cost_usd", 0.0) or 0.0),
            "latency_ms": getattr(usage, "latency_ms", None),
            "attempts": int(getattr(usage, "attempts", 1) or 1),
            "fallback_from": _clip(
                getattr(usage, "fallback_from", None), 128,
            ),
            "offline": bool(getattr(usage, "offline", False)),
            "estimated_tokens": bool(
                getattr(usage, "estimated_tokens", False)
            ),
            "created_at": getattr(usage, "created_at", None) or _iso_now(),
        }
        self._safe("record_model_usage", self._repository.add_model_calls, [record])
        return record

    def record_tool_calls(
        self,
        tool_calls: list[Any],
        *,
        request_id: str | None = None,
        task: str | None = None,
        department_id: str | None = None,
    ) -> int:
        """Persist a run's tool ledger; returns the number of rows written."""
        if not self._enabled or self._repository is None or not tool_calls:
            return 0
        context = get_trace_context()
        resolved_request_id = request_id or context.request_id or ""
        resolved_task = task or context.task
        resolved_department = (
            department_id if department_id is not None else context.department_id
        )
        created_at = _iso_now()
        records: list[dict[str, Any]] = []
        for raw in tool_calls:
            if not isinstance(raw, dict):
                continue
            records.append(
                {
                    "id": str(uuid.uuid4()),
                    "department_id": resolved_department,
                    "request_id": _clip(resolved_request_id, _MAX_REQUEST_ID)
                    or "",
                    "task": _clip_redacted(resolved_task, _MAX_TASK),
                    "tool": _clip(raw.get("tool", ""), 128) or "",
                    "ok": bool(raw.get("ok", False)),
                    "error": (
                        _clip_redacted(raw["error"], 2000)
                        if raw.get("error") is not None else None
                    ),
                    "duration_ms": (
                        float(raw["duration_ms"])
                        if raw.get("duration_ms") is not None
                        else None
                    ),
                    "audit_id": _clip(raw.get("audit_id"), 128),
                    "evidence_ref": _clip_redacted(raw.get("evidence_ref"), 256),
                    "created_at": created_at,
                }
            )
        if not records:
            return 0
        self._safe(
            "record_tool_calls",
            self._repository.add_tool_invocations,
            records,
        )
        return len(records)

    def record_event(
        self,
        type: str,
        *,
        status: str | None = None,
        node: str | None = None,
        data: dict[str, Any] | None = None,
        request_id: str | None = None,
        task: str | None = None,
        department_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Append one lifecycle / node event."""
        if not self._enabled or self._repository is None:
            return None
        context = get_trace_context()
        record = {
            "id": str(uuid.uuid4()),
            "department_id": (
                department_id if department_id is not None
                else context.department_id
            ),
            "request_id": _clip(request_id or context.request_id, _MAX_REQUEST_ID)
            or "",
            "task": _clip_redacted(task or context.task, _MAX_TASK),
            "type": str(type)[:64],
            "node": _clip(node, _MAX_NODE),
            "status": _clip(status, 32),
            "data": redact_value(data or {}),
            "created_at": _iso_now(),
        }
        self._safe("record_event", self._repository.add_task_events, [record])
        return record

    # -- queries ------------------------------------------------------------

    def list_model_calls(self, **filters: Any) -> list[dict[str, Any]]:
        if not self._enabled or self._repository is None:
            return []
        return self._repository.list_model_calls(**filters)

    def count_model_calls(self, **filters: Any) -> int:
        if not self._enabled or self._repository is None:
            return 0
        return self._repository.count_model_calls(**filters)

    def list_tool_invocations(self, **filters: Any) -> list[dict[str, Any]]:
        if not self._enabled or self._repository is None:
            return []
        return self._repository.list_tool_invocations(**filters)

    def count_tool_invocations(self, **filters: Any) -> int:
        if not self._enabled or self._repository is None:
            return 0
        return self._repository.count_tool_invocations(**filters)

    def list_task_events(self, **filters: Any) -> list[dict[str, Any]]:
        if not self._enabled or self._repository is None:
            return []
        return self._repository.list_task_events(**filters)

    def count_task_events(self, **filters: Any) -> int:
        if not self._enabled or self._repository is None:
            return 0
        return self._repository.count_task_events(**filters)

    def cost_summary(self, **filters: Any) -> dict[str, Any]:
        if not self._enabled or self._repository is None:
            return empty_cost_summary()
        return self._repository.cost_summary(**filters)

    def task_trace(
        self,
        request_id: str,
        *,
        limit: int = 500,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> dict[str, Any]:
        """One chronological trace: events, model calls, tools and cost."""
        if not self._enabled or self._repository is None:
            return {
                "request_id": request_id,
                "enabled": False,
                "events": [],
                "model_calls": [],
                "tool_invocations": [],
                "costs": empty_cost_summary(),
            }
        scope: dict[str, Any] = {
            "request_id": request_id,
            "limit": limit,
            "department_id": department_id,
            "department_scoped": department_scoped,
        }
        events = sorted(
            self.list_task_events(**scope), key=lambda row: row.get("seq") or 0,
        )
        model_calls = sorted(
            self.list_model_calls(**scope), key=lambda row: row.get("seq") or 0,
        )
        tools = sorted(
            self.list_tool_invocations(**scope),
            key=lambda row: row.get("seq") or 0,
        )
        costs = self.cost_summary(
            request_id=request_id,
            department_id=department_id,
            department_scoped=department_scoped,
        )
        return {
            "request_id": request_id,
            "enabled": True,
            "events": events,
            "model_calls": model_calls,
            "tool_invocations": tools,
            "costs": costs,
        }
