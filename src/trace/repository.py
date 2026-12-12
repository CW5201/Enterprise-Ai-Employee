"""Trace persistence repositories (Phase 5.2).

Two interchangeable implementations mirror the Task / Audit / Workflow stores:

- :class:`PostgresTraceRepository` — durable ``model_calls``,
  ``tool_invocations`` and ``task_events`` rows when ``TRACE_STORE=postgres``;
- :class:`InMemoryTraceRepository` — capped, process-local store for the default
  deployment and unit tests.

Both return plain ``dict`` records with ISO-8601 timestamps and Python dicts for
JSON payloads, so the API layer never depends on the database.
"""

from __future__ import annotations

import json
import threading
import uuid
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import delete, func, select

from src.db.database import Database, get_database
from src.db.models import ModelCallRecord, TaskEventRecord, ToolInvocationRecord
from src.db.repositories.task_repository import format_timestamp, parse_timestamp

__all__ = [
    "InMemoryTraceRepository",
    "PostgresTraceRepository",
    "TraceRepository",
    "empty_cost_summary",
]


def _json_loads(value: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _json_dumps(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, default=str)


def _as_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return parse_timestamp(str(value))


def empty_cost_summary() -> dict[str, Any]:
    return {
        "calls": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cost_usd": 0.0,
        "by_model": {},
    }


def summarize_cost(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Aggregate model-call rows into totals + a per-model breakdown."""
    summary = empty_cost_summary()
    for row in rows:
        summary["calls"] += 1
        summary["prompt_tokens"] += int(row.get("prompt_tokens") or 0)
        summary["completion_tokens"] += int(row.get("completion_tokens") or 0)
        summary["total_tokens"] += int(row.get("total_tokens") or 0)
        summary["cost_usd"] += float(row.get("cost_usd") or 0.0)
        model = str(row.get("model") or "unknown")
        bucket = summary["by_model"].setdefault(
            model,
            {
                "calls": 0,
                "prompt_tokens": 0,
                "completion_tokens": 0,
                "total_tokens": 0,
                "cost_usd": 0.0,
            },
        )
        bucket["calls"] += 1
        bucket["prompt_tokens"] += int(row.get("prompt_tokens") or 0)
        bucket["completion_tokens"] += int(row.get("completion_tokens") or 0)
        bucket["total_tokens"] += int(row.get("total_tokens") or 0)
        bucket["cost_usd"] += float(row.get("cost_usd") or 0.0)
    summary["cost_usd"] = round(summary["cost_usd"], 8)
    for bucket in summary["by_model"].values():
        bucket["cost_usd"] = round(bucket["cost_usd"], 8)
    return summary


class TraceRepository(Protocol):
    """Persistence contract used by :class:`src.trace.service.TraceService`."""

    def add_model_calls(self, records: list[dict[str, Any]]) -> None: ...

    def list_model_calls(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        model: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
        limit: int | None = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]: ...

    def count_model_calls(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        model: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int: ...

    def add_tool_invocations(self, records: list[dict[str, Any]]) -> None: ...

    def list_tool_invocations(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        tool: str | None = None,
        ok: bool | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
        limit: int | None = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]: ...

    def count_tool_invocations(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        tool: str | None = None,
        ok: bool | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int: ...

    def add_task_events(self, records: list[dict[str, Any]]) -> None: ...

    def list_task_events(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        type: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
        limit: int | None = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]: ...

    def count_task_events(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        type: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int: ...

    def cost_summary(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> dict[str, Any]: ...


# ---------------------------------------------------------------------------
# PostgreSQL
# ---------------------------------------------------------------------------


class PostgresTraceRepository:
    """Durable trace repository backed by the shared ``Database``."""

    def __init__(self, database: Database | None = None) -> None:
        self._database = database

    @property
    def database(self) -> Database:
        return self._database or get_database()

    def _model_call_record(self, row: ModelCallRecord) -> dict[str, Any]:
        return {
            "id": row.id,
            "seq": row.seq,
            "department_id": row.department_id,
            "request_id": row.request_id,
            "task": row.task,
            "node": row.node,
            "model": row.model,
            "provider": row.provider,
            "prompt_tokens": row.prompt_tokens,
            "completion_tokens": row.completion_tokens,
            "total_tokens": row.total_tokens,
            "cost_usd": row.cost_usd,
            "latency_ms": row.latency_ms,
            "attempts": row.attempts,
            "fallback_from": row.fallback_from,
            "offline": row.offline,
            "estimated_tokens": row.estimated_tokens,
            "created_at": format_timestamp(row.created_at),
        }

    def _tool_record(self, row: ToolInvocationRecord) -> dict[str, Any]:
        return {
            "id": row.id,
            "seq": row.seq,
            "department_id": row.department_id,
            "request_id": row.request_id,
            "task": row.task,
            "tool": row.tool,
            "ok": row.ok,
            "error": row.error,
            "duration_ms": row.duration_ms,
            "audit_id": row.audit_id,
            "evidence_ref": row.evidence_ref,
            "created_at": format_timestamp(row.created_at),
        }

    def _event_record(self, row: TaskEventRecord) -> dict[str, Any]:
        return {
            "id": row.id,
            "seq": row.seq,
            "department_id": row.department_id,
            "request_id": row.request_id,
            "task": row.task,
            "type": row.type,
            "node": row.node,
            "status": row.status,
            "data": _json_loads(row.data),
            "created_at": format_timestamp(row.created_at),
        }

    def add_model_calls(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        with self.database.session_scope() as session:
            session.add_all(
                [
                    ModelCallRecord(
                        id=record["id"],
                        department_id=record.get("department_id"),
                        request_id=record.get("request_id") or "",
                        task=record.get("task"),
                        node=record.get("node"),
                        model=record.get("model") or "",
                        provider=record.get("provider") or "",
                        prompt_tokens=int(record.get("prompt_tokens") or 0),
                        completion_tokens=int(
                            record.get("completion_tokens") or 0
                        ),
                        total_tokens=int(record.get("total_tokens") or 0),
                        cost_usd=float(record.get("cost_usd") or 0.0),
                        latency_ms=record.get("latency_ms"),
                        attempts=int(record.get("attempts") or 1),
                        fallback_from=record.get("fallback_from"),
                        offline=bool(record.get("offline")),
                        estimated_tokens=bool(record.get("estimated_tokens")),
                        created_at=_as_datetime(record.get("created_at"))
                        or datetime.now(UTC),
                    )
                    for record in records
                ]
            )

    def list_model_calls(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        model: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
        limit: int | None = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self.database.session() as session:
            stmt = select(ModelCallRecord)
            if request_id:
                stmt = stmt.where(ModelCallRecord.request_id == request_id)
            if task:
                stmt = stmt.where(ModelCallRecord.task == task)
            if model:
                stmt = stmt.where(ModelCallRecord.model == model)
            if department_scoped:
                stmt = stmt.where(ModelCallRecord.department_id == department_id)
            stmt = stmt.order_by(ModelCallRecord.seq.desc()).offset(offset)
            if limit is not None:
                stmt = stmt.limit(limit)
            rows = session.execute(stmt).scalars().all()
            return [self._model_call_record(row) for row in rows]

    def count_model_calls(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        model: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        with self.database.session() as session:
            stmt = select(func.count()).select_from(ModelCallRecord)
            if request_id:
                stmt = stmt.where(ModelCallRecord.request_id == request_id)
            if task:
                stmt = stmt.where(ModelCallRecord.task == task)
            if model:
                stmt = stmt.where(ModelCallRecord.model == model)
            if department_scoped:
                stmt = stmt.where(ModelCallRecord.department_id == department_id)
            return int(session.execute(stmt).scalar_one())

    def add_tool_invocations(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        with self.database.session_scope() as session:
            session.add_all(
                [
                    ToolInvocationRecord(
                        id=record["id"],
                        department_id=record.get("department_id"),
                        request_id=record.get("request_id") or "",
                        task=record.get("task"),
                        tool=record.get("tool") or "",
                        ok=bool(record.get("ok")),
                        error=record.get("error"),
                        duration_ms=record.get("duration_ms"),
                        audit_id=record.get("audit_id"),
                        evidence_ref=record.get("evidence_ref"),
                        created_at=_as_datetime(record.get("created_at"))
                        or datetime.now(UTC),
                    )
                    for record in records
                ]
            )

    def list_tool_invocations(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        tool: str | None = None,
        ok: bool | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
        limit: int | None = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self.database.session() as session:
            stmt = select(ToolInvocationRecord)
            if request_id:
                stmt = stmt.where(ToolInvocationRecord.request_id == request_id)
            if task:
                stmt = stmt.where(ToolInvocationRecord.task == task)
            if tool:
                stmt = stmt.where(ToolInvocationRecord.tool == tool)
            if ok is not None:
                stmt = stmt.where(ToolInvocationRecord.ok == ok)
            if department_scoped:
                stmt = stmt.where(
                    ToolInvocationRecord.department_id == department_id
                )
            stmt = stmt.order_by(ToolInvocationRecord.seq.desc()).offset(offset)
            if limit is not None:
                stmt = stmt.limit(limit)
            rows = session.execute(stmt).scalars().all()
            return [self._tool_record(row) for row in rows]

    def count_tool_invocations(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        tool: str | None = None,
        ok: bool | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        with self.database.session() as session:
            stmt = select(func.count()).select_from(ToolInvocationRecord)
            if request_id:
                stmt = stmt.where(ToolInvocationRecord.request_id == request_id)
            if task:
                stmt = stmt.where(ToolInvocationRecord.task == task)
            if tool:
                stmt = stmt.where(ToolInvocationRecord.tool == tool)
            if ok is not None:
                stmt = stmt.where(ToolInvocationRecord.ok == ok)
            if department_scoped:
                stmt = stmt.where(
                    ToolInvocationRecord.department_id == department_id
                )
            return int(session.execute(stmt).scalar_one())

    def add_task_events(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        with self.database.session_scope() as session:
            session.add_all(
                [
                    TaskEventRecord(
                        id=record["id"],
                        department_id=record.get("department_id"),
                        request_id=record.get("request_id") or "",
                        task=record.get("task"),
                        type=record.get("type") or "",
                        node=record.get("node"),
                        status=record.get("status"),
                        data=_json_dumps(record.get("data")),
                        created_at=_as_datetime(record.get("created_at"))
                        or datetime.now(UTC),
                    )
                    for record in records
                ]
            )

    def list_task_events(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        type: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
        limit: int | None = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self.database.session() as session:
            stmt = select(TaskEventRecord)
            if request_id:
                stmt = stmt.where(TaskEventRecord.request_id == request_id)
            if task:
                stmt = stmt.where(TaskEventRecord.task == task)
            if type:
                stmt = stmt.where(TaskEventRecord.type == type)
            if department_scoped:
                stmt = stmt.where(TaskEventRecord.department_id == department_id)
            stmt = stmt.order_by(TaskEventRecord.seq.desc()).offset(offset)
            if limit is not None:
                stmt = stmt.limit(limit)
            rows = session.execute(stmt).scalars().all()
            return [self._event_record(row) for row in rows]

    def count_task_events(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        type: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        with self.database.session() as session:
            stmt = select(func.count()).select_from(TaskEventRecord)
            if request_id:
                stmt = stmt.where(TaskEventRecord.request_id == request_id)
            if task:
                stmt = stmt.where(TaskEventRecord.task == task)
            if type:
                stmt = stmt.where(TaskEventRecord.type == type)
            if department_scoped:
                stmt = stmt.where(TaskEventRecord.department_id == department_id)
            return int(session.execute(stmt).scalar_one())

    def cost_summary(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> dict[str, Any]:
        rows = self.list_model_calls(
            request_id=request_id,
            task=task,
            department_id=department_id,
            department_scoped=department_scoped,
            limit=None,
        )
        return summarize_cost(rows)

    def clear(self) -> None:
        """Delete every trace row (tests / operator reset)."""
        with self.database.session_scope() as session:
            session.execute(delete(TaskEventRecord))
            session.execute(delete(ToolInvocationRecord))
            session.execute(delete(ModelCallRecord))


# ---------------------------------------------------------------------------
# In-memory
# ---------------------------------------------------------------------------


class InMemoryTraceRepository:
    """Capped, thread-safe, process-local trace repository."""

    def __init__(self, max_records: int = 5000) -> None:
        self._max_records = max(1, int(max_records or 5000))
        self._model_calls: dict[str, dict[str, Any]] = {}
        self._tool_invocations: dict[str, dict[str, Any]] = {}
        self._task_events: dict[str, dict[str, Any]] = {}
        self._lock = threading.RLock()

    def _add(
        self, store: dict[str, dict[str, Any]], records: list[dict[str, Any]],
    ) -> None:
        with self._lock:
            for record in records:
                record = dict(record)
                record.setdefault("id", str(uuid.uuid4()))
                record.setdefault("seq", len(store) + 1)
                record.setdefault(
                    "created_at", datetime.now(UTC).strftime(
                        "%Y-%m-%dT%H:%M:%SZ"
                    ),
                )
                store[record["id"]] = record
            overflow = len(store) - self._max_records
            if overflow > 0:
                oldest = sorted(store.values(), key=lambda r: r["seq"])[:overflow]
                for record in oldest:
                    store.pop(record["id"], None)

    def _list(
        self,
        store: dict[str, dict[str, Any]],
        *,
        filters: list[tuple[str, Any]],
        limit: int | None,
        offset: int,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = list(store.values())
        for key, expected in filters:
            if expected is None:
                continue
            if key == "department_scoped":
                rows = [r for r in rows if r.get("department_id") == expected]
            elif key == "ok":
                rows = [r for r in rows if bool(r.get("ok")) is bool(expected)]
            else:
                rows = [r for r in rows if r.get(key) == expected]
        rows.sort(key=lambda r: r["seq"], reverse=True)
        window = rows[offset:]
        return window if limit is None else window[:limit]

    def _count(
        self,
        store: dict[str, dict[str, Any]],
        *,
        filters: list[tuple[str, Any]],
    ) -> int:
        with self._lock:
            rows = list(store.values())
        for key, expected in filters:
            if expected is None:
                continue
            if key == "department_scoped":
                rows = [r for r in rows if r.get("department_id") == expected]
            elif key == "ok":
                rows = [r for r in rows if bool(r.get("ok")) is bool(expected)]
            else:
                rows = [r for r in rows if r.get(key) == expected]
        return len(rows)

    def add_model_calls(self, records: list[dict[str, Any]]) -> None:
        self._add(self._model_calls, records)

    def list_model_calls(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        model: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
        limit: int | None = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        filters: list[tuple[str, Any]] = [
            ("request_id", request_id),
            ("task", task),
            ("model", model),
        ]
        if department_scoped:
            filters.append(("department_scoped", department_id))
        return self._list(
            self._model_calls, filters=filters, limit=limit, offset=offset,
        )

    def count_model_calls(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        model: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        filters: list[tuple[str, Any]] = [
            ("request_id", request_id),
            ("task", task),
            ("model", model),
        ]
        if department_scoped:
            filters.append(("department_scoped", department_id))
        return self._count(self._model_calls, filters=filters)

    def add_tool_invocations(self, records: list[dict[str, Any]]) -> None:
        self._add(self._tool_invocations, records)

    def list_tool_invocations(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        tool: str | None = None,
        ok: bool | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
        limit: int | None = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        filters: list[tuple[str, Any]] = [
            ("request_id", request_id),
            ("task", task),
            ("tool", tool),
            ("ok", ok),
        ]
        if department_scoped:
            filters.append(("department_scoped", department_id))
        return self._list(
            self._tool_invocations, filters=filters, limit=limit, offset=offset,
        )

    def count_tool_invocations(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        tool: str | None = None,
        ok: bool | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        filters: list[tuple[str, Any]] = [
            ("request_id", request_id),
            ("task", task),
            ("tool", tool),
            ("ok", ok),
        ]
        if department_scoped:
            filters.append(("department_scoped", department_id))
        return self._count(self._tool_invocations, filters=filters)

    def add_task_events(self, records: list[dict[str, Any]]) -> None:
        self._add(self._task_events, records)

    def list_task_events(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        type: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
        limit: int | None = 200,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        filters: list[tuple[str, Any]] = [
            ("request_id", request_id),
            ("task", task),
            ("type", type),
        ]
        if department_scoped:
            filters.append(("department_scoped", department_id))
        return self._list(
            self._task_events, filters=filters, limit=limit, offset=offset,
        )

    def count_task_events(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        type: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        filters: list[tuple[str, Any]] = [
            ("request_id", request_id),
            ("task", task),
            ("type", type),
        ]
        if department_scoped:
            filters.append(("department_scoped", department_id))
        return self._count(self._task_events, filters=filters)

    def cost_summary(
        self,
        *,
        request_id: str | None = None,
        task: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> dict[str, Any]:
        rows = self.list_model_calls(
            request_id=request_id,
            task=task,
            department_id=department_id,
            department_scoped=department_scoped,
            limit=None,
        )
        return summarize_cost(rows)

    def clear(self) -> None:
        with self._lock:
            self._model_calls.clear()
            self._tool_invocations.clear()
            self._task_events.clear()
