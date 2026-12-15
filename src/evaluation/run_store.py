"""Evaluation Center run / case persistence (Phase 6.5).

A run is a background job: one Phase 5 *system* over the enterprise benchmark.
The API creates the run row, the executor updates its progress and finally
stores the aggregate summary plus one case row per scored task.

Backends follow the Phase 1.2 pattern:

- ``memory`` (default) — thread-safe process-local store, capped by
  ``evaluation.run_keep``.  No database required.
- ``postgres`` — the same records in ``evaluation_runs`` / ``evaluation_cases``
  (migration ``0011``); reads / writes degrade to memory if the database is
  not configured.

Records are plain dicts whose JSON fields are already decoded (``summary``,
``failure_categories``, ``expected``, ``predicted``, ``errors``) so the route
layer and the executor share one shape across both backends.
"""

from __future__ import annotations

import copy
import json
import logging
import threading
import uuid
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import delete, func, select

from src.core.config_loader import get_settings
from src.db.database import Database, get_database
from src.db.models import EvaluationCaseRecord, EvaluationRunRecord
from src.db.repositories.task_repository import format_timestamp, parse_timestamp

__all__ = [
    "EvaluationRunStore",
    "InMemoryEvaluationRunStore",
    "PostgresEvaluationRunStore",
    "get_run_store",
    "reset_run_store",
]

logger = logging.getLogger("eae.evaluation.store")

_MEMORY_LOCK = threading.Lock()
_MEMORY_STORE: InMemoryEvaluationRunStore | None = None
_WARNED = False


def _now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _dump(value: Any) -> str:
    return json.dumps(value if value is not None else {}, ensure_ascii=False, default=str)


def _load(raw: str | None, fallback: Any) -> Any:
    if not raw:
        return copy.deepcopy(fallback)
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return copy.deepcopy(fallback)


class EvaluationRunStore(Protocol):
    """Persistence contract used by the evaluation route and executor."""

    def create_run(self, record: dict[str, Any]) -> dict[str, Any]: ...

    def update_run(self, run_id: str, **fields: Any) -> dict[str, Any] | None: ...

    def get_run(self, run_id: str) -> dict[str, Any] | None: ...

    def list_runs(
        self,
        limit: int | None = 50,
        offset: int = 0,
        *,
        status: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]: ...

    def count_runs(
        self,
        *,
        status: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int: ...

    def add_cases(self, run_id: str, cases: list[dict[str, Any]]) -> None: ...

    def list_cases(
        self,
        run_id: str,
        limit: int | None = 50,
        offset: int = 0,
        *,
        failed_only: bool = False,
    ) -> list[dict[str, Any]]: ...

    def count_cases(self, run_id: str, *, failed_only: bool = False) -> int: ...

    def prune(self, max_runs: int) -> None: ...


# ---------------------------------------------------------------------------
# In-memory backend
# ---------------------------------------------------------------------------


class InMemoryEvaluationRunStore:
    """Thread-safe map of runs and their cases (default backend)."""

    def __init__(self, *, max_runs: int = 100, max_cases_per_run: int = 2000) -> None:
        self._runs: dict[str, dict[str, Any]] = {}
        self._cases: dict[str, list[dict[str, Any]]] = {}
        self._seq = 0
        self._max_runs = max(max_runs, 1)
        self._max_cases_per_run = max(max_cases_per_run, 1)
        self._lock = threading.Lock()

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    def clear(self) -> None:
        with self._lock:
            self._runs.clear()
            self._cases.clear()
            self._seq = 0

    def create_run(self, record: dict[str, Any]) -> dict[str, Any]:
        stored = copy.deepcopy(record)
        stored.setdefault("id", str(uuid.uuid4()))
        with self._lock:
            stored["seq"] = self._next_seq()
            self._runs[str(stored["id"])] = stored
            self._cases.setdefault(str(stored["id"]), [])
            self._evict()
            return copy.deepcopy(stored)

    def update_run(self, run_id: str, **fields: Any) -> dict[str, Any] | None:
        with self._lock:
            current = self._runs.get(run_id)
            if current is None:
                return None
            for key, value in fields.items():
                current[key] = copy.deepcopy(value)
            return copy.deepcopy(current)

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self._lock:
            current = self._runs.get(run_id)
            return copy.deepcopy(current) if current is not None else None

    def list_runs(
        self,
        limit: int | None = 50,
        offset: int = 0,
        *,
        status: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = sorted(self._runs.values(), key=lambda r: r["seq"], reverse=True)
            rows = [
                r
                for r in rows
                if self._matches(r, status, department_id, department_scoped)
            ]
            sliced = rows[offset:] if offset else rows
            if limit is not None:
                sliced = sliced[:limit]
            return [copy.deepcopy(r) for r in sliced]

    def count_runs(
        self,
        *,
        status: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        with self._lock:
            return sum(
                1
                for r in self._runs.values()
                if self._matches(r, status, department_id, department_scoped)
            )

    @staticmethod
    def _matches(
        record: dict[str, Any],
        status: str | None,
        department_id: str | None,
        department_scoped: bool,
    ) -> bool:
        if status and record.get("status") != status:
            return False
        return not (
            department_scoped
            and record.get("department_id") != department_id
        )

    def add_cases(self, run_id: str, cases: list[dict[str, Any]]) -> None:
        if not cases:
            return
        with self._lock:
            bucket = self._cases.setdefault(run_id, [])
            for case in cases:
                stored = copy.deepcopy(case)
                stored.setdefault("id", str(uuid.uuid4()))
                stored["run_id"] = run_id
                stored["seq"] = self._next_seq()
                bucket.append(stored)
            if len(bucket) > self._max_cases_per_run:
                del bucket[: len(bucket) - self._max_cases_per_run]

    def list_cases(
        self,
        run_id: str,
        limit: int | None = 50,
        offset: int = 0,
        *,
        failed_only: bool = False,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = [
                c
                for c in self._cases.get(run_id, [])
                if not failed_only or not c.get("success", False)
            ]
            rows.sort(key=lambda c: c.get("case_index", 0))
            sliced = rows[offset:] if offset else rows
            if limit is not None:
                sliced = sliced[:limit]
            return [copy.deepcopy(c) for c in sliced]

    def count_cases(self, run_id: str, *, failed_only: bool = False) -> int:
        with self._lock:
            return sum(
                1
                for c in self._cases.get(run_id, [])
                if not failed_only or not c.get("success", False)
            )

    def prune(self, max_runs: int) -> None:
        if max_runs <= 0:
            return
        with self._lock:
            ordered = sorted(self._runs.values(), key=lambda r: r["seq"])
            for record in ordered[: max(0, len(ordered) - max_runs)]:
                self._runs.pop(record["id"], None)
                self._cases.pop(record["id"], None)

    def _evict(self) -> None:
        if len(self._runs) <= self._max_runs:
            return
        ordered = sorted(self._runs.values(), key=lambda r: r["seq"])
        for record in ordered[: len(self._runs) - self._max_runs]:
            self._runs.pop(record["id"], None)
            self._cases.pop(record["id"], None)


# ---------------------------------------------------------------------------
# PostgreSQL backend
# ---------------------------------------------------------------------------


class PostgresEvaluationRunStore:
    """SQLAlchemy-backed :class:`EvaluationRunStore`."""

    def __init__(self, database: Database | None = None) -> None:
        self._database = database

    @property
    def database(self) -> Database:
        return self._database or get_database()

    # -- runs ---------------------------------------------------------------

    @staticmethod
    def _run_values(record: dict[str, Any]) -> dict[str, Any]:
        values: dict[str, Any] = {}
        for key in (
            "department_id",
            "system",
            "kind",
            "dataset",
            "status",
            "offline",
            "task_limit",
            "total_tasks",
            "completed_tasks",
            "failed_tasks",
            "error",
            "requested_by",
        ):
            if key in record:
                values[key] = record[key]
        if "summary" in record:
            values["summary"] = _dump(record.get("summary") or {})
        if "created_at" in record and record["created_at"]:
            values["created_at"] = parse_timestamp(str(record["created_at"]))
        for key in ("started_at", "completed_at"):
            if key in record:
                raw = record[key]
                values[key] = parse_timestamp(str(raw)) if raw else None
        return values

    @staticmethod
    def _to_run(row: EvaluationRunRecord) -> dict[str, Any]:
        return {
            "id": row.id,
            "seq": row.seq,
            "department_id": row.department_id,
            "system": row.system,
            "kind": row.kind,
            "dataset": row.dataset,
            "status": row.status,
            "offline": row.offline,
            "task_limit": row.task_limit,
            "total_tasks": row.total_tasks,
            "completed_tasks": row.completed_tasks,
            "failed_tasks": row.failed_tasks,
            "summary": _load(row.summary, {}),
            "error": row.error,
            "requested_by": row.requested_by,
            "created_at": format_timestamp(row.created_at),
            "started_at": (
                format_timestamp(row.started_at) if row.started_at else None
            ),
            "completed_at": (
                format_timestamp(row.completed_at) if row.completed_at else None
            ),
        }

    def create_run(self, record: dict[str, Any]) -> dict[str, Any]:
        values = self._run_values(record)
        values.setdefault("summary", _dump({}))
        with self.database.session_scope() as session:
            row = EvaluationRunRecord(id=str(record["id"]), **values)
            session.add(row)
            session.flush()
            return self._to_run(row)

    def update_run(self, run_id: str, **fields: Any) -> dict[str, Any] | None:
        values = self._run_values(fields)
        with self.database.session_scope() as session:
            row = session.get(EvaluationRunRecord, run_id)
            if row is None:
                return None
            for key, value in values.items():
                setattr(row, key, value)
            session.flush()
            return self._to_run(row)

    def get_run(self, run_id: str) -> dict[str, Any] | None:
        with self.database.session_scope() as session:
            row = session.get(EvaluationRunRecord, run_id)
            return self._to_run(row) if row is not None else None

    def list_runs(
        self,
        limit: int | None = 50,
        offset: int = 0,
        *,
        status: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]:
        statement = select(EvaluationRunRecord).order_by(
            EvaluationRunRecord.seq.desc()
        )
        if status:
            statement = statement.where(EvaluationRunRecord.status == status)
        if department_scoped:
            if department_id is None:
                statement = statement.where(
                    EvaluationRunRecord.department_id.is_(None)
                )
            else:
                statement = statement.where(
                    EvaluationRunRecord.department_id == department_id
                )
        if offset:
            statement = statement.offset(offset)
        if limit is not None:
            statement = statement.limit(limit)
        with self.database.session_scope() as session:
            rows = session.scalars(statement).all()
            return [self._to_run(row) for row in rows]

    def count_runs(
        self,
        *,
        status: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        statement = select(func.count()).select_from(EvaluationRunRecord)
        if status:
            statement = statement.where(EvaluationRunRecord.status == status)
        if department_scoped:
            if department_id is None:
                statement = statement.where(
                    EvaluationRunRecord.department_id.is_(None)
                )
            else:
                statement = statement.where(
                    EvaluationRunRecord.department_id == department_id
                )
        with self.database.session_scope() as session:
            return int(session.scalar(statement) or 0)

    # -- cases --------------------------------------------------------------

    @staticmethod
    def _case_values(run_id: str, record: dict[str, Any]) -> dict[str, Any]:
        values: dict[str, Any] = {
            "run_id": run_id,
            "case_index": int(record.get("case_index", 0)),
            "task_id": str(record.get("task_id", "")),
            "task_type": record.get("task_type"),
            "difficulty": record.get("difficulty"),
            "success": bool(record.get("success", False)),
            "route_correct": bool(record.get("route_correct", False)),
            "tool_f1": record.get("tool_f1"),
            "answer_exact": bool(record.get("answer_exact", False)),
            "any_error": bool(record.get("any_error", False)),
            "latency_ms": record.get("latency_ms"),
            "failure_categories": _dump(record.get("failure_categories") or []),
            "expected": _dump(record.get("expected") or {}),
            "predicted": _dump(record.get("predicted") or {}),
            "errors": _dump(record.get("errors") or []),
            "created_at": parse_timestamp(
                str(record.get("created_at") or _now_iso())
            ),
        }
        return values

    @staticmethod
    def _to_case(row: EvaluationCaseRecord) -> dict[str, Any]:
        return {
            "id": row.id,
            "seq": row.seq,
            "run_id": row.run_id,
            "case_index": row.case_index,
            "task_id": row.task_id,
            "task_type": row.task_type,
            "difficulty": row.difficulty,
            "success": row.success,
            "route_correct": row.route_correct,
            "tool_f1": row.tool_f1,
            "answer_exact": row.answer_exact,
            "any_error": row.any_error,
            "latency_ms": row.latency_ms,
            "failure_categories": _load(row.failure_categories, []),
            "expected": _load(row.expected, {}),
            "predicted": _load(row.predicted, {}),
            "errors": _load(row.errors, []),
            "created_at": format_timestamp(row.created_at),
        }

    def add_cases(self, run_id: str, cases: list[dict[str, Any]]) -> None:
        if not cases:
            return
        with self.database.session_scope() as session:
            for case in cases:
                session.add(
                    EvaluationCaseRecord(
                        id=str(case.get("id") or uuid.uuid4()),
                        **self._case_values(run_id, case),
                    )
                )

    def list_cases(
        self,
        run_id: str,
        limit: int | None = 50,
        offset: int = 0,
        *,
        failed_only: bool = False,
    ) -> list[dict[str, Any]]:
        statement = (
            select(EvaluationCaseRecord)
            .where(EvaluationCaseRecord.run_id == run_id)
            .order_by(EvaluationCaseRecord.case_index.asc())
        )
        if failed_only:
            statement = statement.where(EvaluationCaseRecord.success.is_(False))
        if offset:
            statement = statement.offset(offset)
        if limit is not None:
            statement = statement.limit(limit)
        with self.database.session_scope() as session:
            rows = session.scalars(statement).all()
            return [self._to_case(row) for row in rows]

    def count_cases(self, run_id: str, *, failed_only: bool = False) -> int:
        statement = (
            select(func.count())
            .select_from(EvaluationCaseRecord)
            .where(EvaluationCaseRecord.run_id == run_id)
        )
        if failed_only:
            statement = statement.where(EvaluationCaseRecord.success.is_(False))
        with self.database.session_scope() as session:
            return int(session.scalar(statement) or 0)

    def prune(self, max_runs: int) -> None:
        if max_runs <= 0:
            return
        with self.database.session_scope() as session:
            cutoff = session.scalar(
                select(EvaluationRunRecord.seq)
                .order_by(EvaluationRunRecord.seq.desc())
                .offset(max_runs - 1)
                .limit(1)
            )
            if cutoff is not None:
                session.execute(
                    delete(EvaluationRunRecord).where(
                        EvaluationRunRecord.seq < cutoff
                    )
                )


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------


def get_run_store() -> EvaluationRunStore:
    """Return the configured run store (PostgreSQL when enabled, else memory)."""
    global _MEMORY_STORE, _WARNED

    settings = get_settings()
    backend = settings.persistence.evaluation_store
    if backend == "postgres":
        if settings.database.configured:
            return PostgresEvaluationRunStore()
        if not _WARNED:
            _WARNED = True
            logger.warning(
                "evaluation_store=postgres but PostgreSQL is not configured "
                "(set POSTGRES_ENABLED=true / DATABASE_URL); falling back to "
                "the in-memory store",
            )
    elif backend != "memory" and not _WARNED:
        _WARNED = True
        logger.warning(
            "unknown evaluation_store=%r; falling back to the in-memory store "
            "(valid values: memory, postgres)",
            backend,
        )

    with _MEMORY_LOCK:
        if _MEMORY_STORE is None:
            _MEMORY_STORE = InMemoryEvaluationRunStore(
                max_runs=settings.evaluation.run_keep,
            )
        return _MEMORY_STORE


def reset_run_store() -> None:
    """Drop the process-local store (tests / graceful shutdown)."""
    global _MEMORY_STORE, _WARNED
    with _MEMORY_LOCK:
        _MEMORY_STORE = None
        _WARNED = False
