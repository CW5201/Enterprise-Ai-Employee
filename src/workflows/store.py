"""Workflow run / event persistence (Phase 4.2).

Two interchangeable repositories, mirroring the Phase 1.2 / 4.1 pattern:

- :class:`PostgresWorkflowRepository` — durable runs + append-only events, used
  when ``WORKFLOWS_STORE=postgres`` and PostgreSQL is configured;
- :class:`InMemoryWorkflowRepository` — process-local store for the default
  deployment and unit tests.

Both return plain ``dict`` records with ISO-8601 timestamps and Python
``dict`` JSON payloads, so the API layer projects them without a database
dependency.  ``create_run`` is idempotency-aware: a duplicate
``idempotency_key`` returns the existing run instead of inserting a second one.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from src.db.database import Database, get_database
from src.db.models import WorkflowEventRecord, WorkflowRunRecord
from src.db.repositories.task_repository import format_timestamp, parse_timestamp

__all__ = [
    "InMemoryWorkflowRepository",
    "PostgresWorkflowRepository",
    "WorkflowRepository",
]


def _as_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return parse_timestamp(str(value))


def _json_loads(value: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _json_dumps(value: Any) -> str:
    return json.dumps(value or {}, ensure_ascii=False, default=str)


class WorkflowRepository(Protocol):
    """Persistence contract used by the workflow runner / routes."""

    def create_run(self, record: dict[str, Any]) -> tuple[dict[str, Any], bool]: ...

    def get_run(self, run_id: str) -> dict[str, Any] | None: ...

    def find_idempotency(self, key: str) -> dict[str, Any] | None: ...

    def list_runs(
        self,
        limit: int | None = 200,
        offset: int = 0,
        *,
        status: str | None = None,
        workflow_key: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]: ...

    def count_runs(
        self,
        *,
        status: str | None = None,
        workflow_key: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int: ...

    def update_run(
        self, run_id: str, fields: dict[str, Any],
    ) -> dict[str, Any] | None: ...

    def add_event(self, record: dict[str, Any]) -> dict[str, Any]: ...

    def list_events(
        self, run_id: str, limit: int = 500, offset: int = 0,
    ) -> list[dict[str, Any]]: ...


class PostgresWorkflowRepository:
    """SQLAlchemy-backed :class:`WorkflowRepository`."""

    def __init__(self, database: Database | None = None) -> None:
        self._database = database

    @property
    def database(self) -> Database:
        return self._database or get_database()

    # -- mapping ------------------------------------------------------------

    def _run_record(self, row: WorkflowRunRecord) -> dict[str, Any]:
        return {
            "id": row.id,
            "seq": row.seq,
            "department_id": row.department_id,
            "workflow_key": row.workflow_key,
            "workflow_name": row.workflow_name,
            "definition_version": row.definition_version,
            "status": row.status,
            "current_step": row.current_step,
            "thread_id": row.thread_id,
            "idempotency_key": row.idempotency_key,
            "retry_of": row.retry_of,
            "inputs": _json_loads(row.inputs),
            "results": _json_loads(row.results),
            "error": row.error,
            "requested_by": row.requested_by,
            "created_at": format_timestamp(row.created_at),
            "updated_at": format_timestamp(row.updated_at),
            "completed_at": (
                format_timestamp(row.completed_at) if row.completed_at else None
            ),
        }

    def _event_record(self, row: WorkflowEventRecord) -> dict[str, Any]:
        return {
            "id": row.id,
            "seq": row.seq,
            "run_id": row.run_id,
            "type": row.type,
            "step_id": row.step_id,
            "status": row.status,
            "data": _json_loads(row.data),
            "created_at": format_timestamp(row.created_at),
        }

    def _run_values(self, record: dict[str, Any]) -> dict[str, Any]:
        created = _as_datetime(record.get("created_at")) or datetime.now(UTC)
        updated = _as_datetime(record.get("updated_at")) or created
        return {
            "department_id": (
                str(record["department_id"])
                if record.get("department_id") is not None
                else None
            ),
            "workflow_key": str(record.get("workflow_key", ""))[:128],
            "workflow_name": str(record.get("workflow_name", ""))[:128],
            "definition_version": int(record.get("definition_version", 1) or 1),
            "status": str(record.get("status", "pending"))[:24],
            "current_step": (
                str(record["current_step"])[:128]
                if record.get("current_step")
                else None
            ),
            "thread_id": str(record.get("thread_id", ""))[:128],
            "idempotency_key": (
                str(record["idempotency_key"])[:200]
                if record.get("idempotency_key")
                else None
            ),
            "retry_of": (
                str(record["retry_of"])[:36]
                if record.get("retry_of")
                else None
            ),
            "inputs": _json_dumps(record.get("inputs")),
            "results": _json_dumps(record.get("results")),
            "error": record.get("error"),
            "requested_by": (
                str(record["requested_by"])[:128]
                if record.get("requested_by")
                else None
            ),
            "created_at": created,
            "updated_at": updated,
            "completed_at": _as_datetime(record.get("completed_at")),
        }

    # -- runs ---------------------------------------------------------------

    def create_run(self, record: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        values = self._run_values(record)
        try:
            with self.database.session_scope() as session:
                session.add(WorkflowRunRecord(id=str(record["id"]), **values))
        except IntegrityError:
            key = values["idempotency_key"]
            if key:
                existing = self.find_idempotency(key)
                if existing is not None:
                    return existing, False
            existing = self.get_run(str(record["id"]))
            if existing is not None:
                return existing, False
            raise
        created = self.get_run(str(record["id"]))
        if created is None:  # pragma: no cover - defensive
            raise RuntimeError("workflow run vanished after insert")
        return created, True

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.database.session_scope() as session:
            row = session.get(WorkflowRunRecord, run_id)
            return self._run_record(row) if row is not None else None

    def find_idempotency(self, key: str) -> dict[str, Any] | None:
        statement = select(WorkflowRunRecord).where(
            WorkflowRunRecord.idempotency_key == key,
        )
        with self.database.session_scope() as session:
            row = session.scalars(statement.limit(1)).first()
            return self._run_record(row) if row is not None else None

    def list_runs(
        self,
        limit: int | None = 200,
        offset: int = 0,
        *,
        status: str | None = None,
        workflow_key: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]:
        statement = select(WorkflowRunRecord).order_by(
            WorkflowRunRecord.seq.desc(),
        )
        if status:
            statement = statement.where(WorkflowRunRecord.status == status)
        if workflow_key:
            statement = statement.where(
                WorkflowRunRecord.workflow_key == workflow_key,
            )
        if department_scoped:
            if department_id is None:
                statement = statement.where(
                    WorkflowRunRecord.department_id.is_(None),
                )
            else:
                statement = statement.where(
                    WorkflowRunRecord.department_id == department_id,
                )
        if offset:
            statement = statement.offset(offset)
        if limit is not None:
            statement = statement.limit(limit)
        with self.database.session_scope() as session:
            rows = session.scalars(statement).all()
            return [self._run_record(row) for row in rows]

    def count_runs(
        self,
        *,
        status: str | None = None,
        workflow_key: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        statement = select(func.count()).select_from(WorkflowRunRecord)
        if status:
            statement = statement.where(WorkflowRunRecord.status == status)
        if workflow_key:
            statement = statement.where(
                WorkflowRunRecord.workflow_key == workflow_key,
            )
        if department_scoped:
            if department_id is None:
                statement = statement.where(
                    WorkflowRunRecord.department_id.is_(None),
                )
            else:
                statement = statement.where(
                    WorkflowRunRecord.department_id == department_id,
                )
        with self.database.session_scope() as session:
            return int(session.scalar(statement) or 0)

    def update_run(
        self, run_id: str, fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        values: dict[str, Any] = {}
        for key in (
            "status",
            "current_step",
            "thread_id",
            "retry_of",
            "requested_by",
            "error",
        ):
            if key in fields:
                value = fields[key]
                if key == "current_step" and value is not None:
                    value = str(value)[:128]
                values[key] = value
        for key in ("inputs", "results"):
            if key in fields:
                values[key] = _json_dumps(fields[key])
        if "completed_at" in fields:
            values["completed_at"] = _as_datetime(fields["completed_at"])
        values["updated_at"] = _as_datetime(
            fields.get("updated_at"),
        ) or datetime.now(UTC)
        if not values:
            return self.get_run(run_id)
        with self.database.session_scope() as session:
            row = session.get(WorkflowRunRecord, run_id)
            if row is None:
                return None
            for key, value in values.items():
                setattr(row, key, value)
            session.flush()
            return self._run_record(row)

    # -- events -------------------------------------------------------------

    def add_event(self, record: dict[str, Any]) -> dict[str, Any]:
        moment = _as_datetime(record.get("created_at")) or datetime.now(UTC)
        with self.database.session_scope() as session:
            row = WorkflowEventRecord(
                id=str(record["id"]),
                run_id=str(record["run_id"]),
                type=str(record.get("type", "event"))[:64],
                step_id=(
                    str(record["step_id"])[:128]
                    if record.get("step_id")
                    else None
                ),
                status=(
                    str(record["status"])[:24]
                    if record.get("status")
                    else None
                ),
                data=_json_dumps(record.get("data")),
                created_at=moment,
            )
            session.add(row)
            session.flush()
            return self._event_record(row)

    def list_events(
        self, run_id: str, limit: int = 500, offset: int = 0,
    ) -> list[dict[str, Any]]:
        statement = (
            select(WorkflowEventRecord)
            .where(WorkflowEventRecord.run_id == run_id)
            .order_by(WorkflowEventRecord.seq.asc())
        )
        if offset:
            statement = statement.offset(offset)
        if limit is not None:
            statement = statement.limit(limit)
        with self.database.session_scope() as session:
            rows = session.scalars(statement).all()
            return [self._event_record(row) for row in rows]


class InMemoryWorkflowRepository:
    """Process-local :class:`WorkflowRepository` (default / tests)."""

    def __init__(self) -> None:
        self._runs: dict[str, dict[str, Any]] = {}
        self._events: dict[str, list[dict[str, Any]]] = {}
        self._run_seq = 0
        self._event_seq = 0
        self._lock = threading.RLock()

    def _copy_run(self, record: dict[str, Any]) -> dict[str, Any]:
        clone = dict(record)
        clone["inputs"] = dict(record.get("inputs") or {})
        clone["results"] = dict(record.get("results") or {})
        return clone

    def _copy_event(self, record: dict[str, Any]) -> dict[str, Any]:
        clone = dict(record)
        clone["data"] = dict(record.get("data") or {})
        return clone

    def _find_idempotency_locked(self, key: str) -> dict[str, Any] | None:
        if not key:
            return None
        for record in self._runs.values():
            if record.get("idempotency_key") == key:
                return record
        return None

    def create_run(self, record: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        with self._lock:
            key = record.get("idempotency_key")
            if key:
                existing = self._find_idempotency_locked(str(key))
                if existing is not None:
                    return self._copy_run(existing), False
            self._run_seq += 1
            now = format_timestamp(datetime.now(UTC))
            row = {
                "id": str(record["id"]),
                "seq": self._run_seq,
                "department_id": record.get("department_id"),
                "workflow_key": str(record.get("workflow_key", "")),
                "workflow_name": str(record.get("workflow_name", "")),
                "definition_version": int(
                    record.get("definition_version", 1) or 1,
                ),
                "status": str(record.get("status", "pending")),
                "current_step": record.get("current_step"),
                "thread_id": str(record.get("thread_id", "")),
                "idempotency_key": (
                    str(key) if key else None
                ),
                "retry_of": record.get("retry_of"),
                "inputs": dict(record.get("inputs") or {}),
                "results": dict(record.get("results") or {}),
                "error": record.get("error"),
                "requested_by": record.get("requested_by"),
                "created_at": str(record.get("created_at") or now),
                "updated_at": str(record.get("updated_at") or now),
                "completed_at": record.get("completed_at"),
            }
            self._runs[row["id"]] = row
            return self._copy_run(row), True

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._runs.get(run_id)
            return self._copy_run(row) if row is not None else None

    def find_idempotency(self, key: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._find_idempotency_locked(key)
            return self._copy_run(row) if row is not None else None

    def list_runs(
        self,
        limit: int | None = 200,
        offset: int = 0,
        *,
        status: str | None = None,
        workflow_key: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = sorted(
                self._runs.values(),
                key=lambda row: row["seq"],
                reverse=True,
            )
            selected: list[dict[str, Any]] = []
            for row in rows:
                if status and row["status"] != status:
                    continue
                if workflow_key and row["workflow_key"] != workflow_key:
                    continue
                if department_scoped and row.get("department_id") != department_id:
                    continue
                selected.append(self._copy_run(row))
        if offset:
            selected = selected[offset:]
        if limit is not None:
            selected = selected[:limit]
        return selected

    def count_runs(
        self,
        *,
        status: str | None = None,
        workflow_key: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        return len(
            self.list_runs(
                limit=None,
                status=status,
                workflow_key=workflow_key,
                department_id=department_id,
                department_scoped=department_scoped,
            )
        )

    def update_run(
        self, run_id: str, fields: dict[str, Any],
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self._runs.get(run_id)
            if row is None:
                return None
            for key in (
                "status",
                "current_step",
                "thread_id",
                "retry_of",
                "requested_by",
                "error",
                "completed_at",
            ):
                if key in fields:
                    row[key] = fields[key]
            for key in ("inputs", "results"):
                if key in fields:
                    row[key] = dict(fields[key] or {})
            row["updated_at"] = str(
                fields.get("updated_at")
                or format_timestamp(datetime.now(UTC))
            )
            return self._copy_run(row)

    def add_event(self, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            self._event_seq += 1
            row = {
                "id": str(record["id"]),
                "seq": self._event_seq,
                "run_id": str(record["run_id"]),
                "type": str(record.get("type", "event")),
                "step_id": record.get("step_id"),
                "status": record.get("status"),
                "data": dict(record.get("data") or {}),
                "created_at": str(
                    record.get("created_at")
                    or format_timestamp(datetime.now(UTC))
                ),
            }
            self._events.setdefault(row["run_id"], []).append(row)
            return self._copy_event(row)

    def list_events(
        self, run_id: str, limit: int = 500, offset: int = 0,
    ) -> list[dict[str, Any]]:
        with self._lock:
            events = list(self._events.get(run_id, []))
        if offset:
            events = events[offset:]
        if limit is not None:
            events = events[:limit]
        return [self._copy_event(event) for event in events]
