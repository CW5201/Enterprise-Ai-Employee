"""Task history persistence (Phase 1.2).

The route layer keeps the Phase 6 in-memory store as the source of truth for
the current process.  When ``TASK_STORE_BACKEND=postgres`` the route mirrors
every write here and prefers these reads, so task history survives a restart.

This module intentionally exposes plain ``dict`` records: the API response
models already project from that shape and Phase 1.2 must not change the
response contract.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import delete, func, select

from src.db.database import Database, get_database
from src.db.models import TaskRecord

__all__ = [
    "PostgresTaskRepository",
    "TaskRepository",
    "format_timestamp",
    "parse_timestamp",
]


def parse_timestamp(value: str) -> datetime:
    """Parse the API's ISO-8601 ``...Z`` string into an aware UTC datetime."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def format_timestamp(value: datetime) -> str:
    """Render a datetime the same way the in-memory store does."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class TaskRepository(Protocol):
    """Persistence contract used by the task route."""

    def upsert(self, record: dict[str, Any]) -> None: ...

    def get(self, task_id: str) -> dict[str, Any] | None: ...

    def list(
        self,
        limit: int | None = 200,
        offset: int = 0,
        *,
        status: str | None = None,
        route: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]: ...

    def count(
        self,
        *,
        status: str | None = None,
        route: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int: ...

    def prune(self, max_rows: int) -> None: ...


class PostgresTaskRepository:
    """SQLAlchemy-backed :class:`TaskRepository`."""

    def __init__(self, database: Database | None = None) -> None:
        self._database = database

    @property
    def database(self) -> Database:
        return self._database or get_database()

    def _to_record(self, row: TaskRecord) -> dict[str, Any]:
        return {
            "id": row.id,
            "seq": row.seq,
            "department_id": row.department_id,
            "question": row.question,
            "status": row.status,
            "route": row.route,
            "answer": row.answer,
            "created_at": format_timestamp(row.created_at),
            "completed_at": (
                format_timestamp(row.completed_at) if row.completed_at else None
            ),
            "latency_ms": row.latency_ms,
        }

    def upsert(self, record: dict[str, Any]) -> None:
        values: dict[str, Any] = {
            "department_id": (
                str(record["department_id"])
                if record.get("department_id") is not None
                else None
            ),
            "question": str(record.get("question", "")),
            "status": str(record.get("status", ""))[:64],
            "route": str(record.get("route", ""))[:64],
            "answer": str(record.get("answer", "")),
            "created_at": parse_timestamp(str(record["created_at"])),
            "completed_at": (
                parse_timestamp(str(record["completed_at"]))
                if record.get("completed_at")
                else None
            ),
            "latency_ms": record.get("latency_ms"),
        }
        with self.database.session_scope() as session:
            row = session.get(TaskRecord, str(record["id"]))
            if row is None:
                session.add(TaskRecord(id=str(record["id"]), **values))
            else:
                for key, value in values.items():
                    setattr(row, key, value)

    def get(self, task_id: str) -> dict[str, Any] | None:
        with self.database.session_scope() as session:
            row = session.get(TaskRecord, task_id)
            return self._to_record(row) if row is not None else None

    def list(
        self,
        limit: int | None = 200,
        offset: int = 0,
        *,
        status: str | None = None,
        route: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]:
        statement = select(TaskRecord).order_by(TaskRecord.seq.desc())
        if status:
            statement = statement.where(TaskRecord.status == status)
        if route:
            statement = statement.where(TaskRecord.route == route)
        if department_scoped:
            if department_id is None:
                statement = statement.where(TaskRecord.department_id.is_(None))
            else:
                statement = statement.where(
                    TaskRecord.department_id == department_id
                )
        if offset:
            statement = statement.offset(offset)
        if limit is not None:
            statement = statement.limit(limit)
        with self.database.session_scope() as session:
            rows = session.scalars(statement).all()
            return [self._to_record(row) for row in rows]

    def count(
        self,
        *,
        status: str | None = None,
        route: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        statement = select(func.count()).select_from(TaskRecord)
        if status:
            statement = statement.where(TaskRecord.status == status)
        if route:
            statement = statement.where(TaskRecord.route == route)
        if department_scoped:
            if department_id is None:
                statement = statement.where(TaskRecord.department_id.is_(None))
            else:
                statement = statement.where(
                    TaskRecord.department_id == department_id
                )
        with self.database.session_scope() as session:
            return int(session.scalar(statement) or 0)

    def prune(self, max_rows: int) -> None:
        if max_rows <= 0:
            return
        with self.database.session_scope() as session:
            cutoff = session.scalar(
                select(TaskRecord.seq)
                .order_by(TaskRecord.seq.desc())
                .offset(max_rows - 1)
                .limit(1)
            )
            if cutoff is not None:
                session.execute(delete(TaskRecord).where(TaskRecord.seq < cutoff))
