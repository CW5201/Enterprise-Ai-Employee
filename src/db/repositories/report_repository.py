"""Report persistence (Phase 1.2).

Mirrors the in-memory report store.  The Markdown body is persisted directly
(no MinIO in this phase), so report detail and download survive a restart.
"""

from __future__ import annotations

from typing import Any, Protocol

from sqlalchemy import delete, func, select

from src.db.database import Database, get_database
from src.db.models import ReportRecord
from src.db.repositories.task_repository import format_timestamp, parse_timestamp

__all__ = ["PostgresReportRepository", "ReportRepository"]


class ReportRepository(Protocol):
    """Persistence contract used by the report route."""

    def upsert(self, record: dict[str, Any]) -> None: ...

    def get(self, report_id: str) -> dict[str, Any] | None: ...

    def list(
        self,
        limit: int | None = 200,
        offset: int = 0,
        *,
        request_id: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]: ...

    def count(
        self,
        *,
        request_id: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int: ...

    def prune(self, max_rows: int) -> None: ...


class PostgresReportRepository:
    """SQLAlchemy-backed :class:`ReportRepository`."""

    def __init__(self, database: Database | None = None) -> None:
        self._database = database

    @property
    def database(self) -> Database:
        return self._database or get_database()

    def _to_record(self, row: ReportRecord) -> dict[str, Any]:
        return {
            "id": row.id,
            "seq": row.seq,
            "department_id": row.department_id,
            "title": row.title,
            "question": row.question,
            "request_id": row.request_id,
            "created_at": format_timestamp(row.created_at),
            "format": row.format,
            "markdown": row.markdown,
            "object_key": row.object_key,
            "content_chars": row.content_chars,
            "evidence_count": row.evidence_count,
            "supported_claims": row.supported_claims,
            "unsupported_claims": row.unsupported_claims,
            "conflicts": row.conflicts,
        }

    def upsert(self, record: dict[str, Any]) -> None:
        values: dict[str, Any] = {
            "department_id": (
                str(record["department_id"])
                if record.get("department_id") is not None
                else None
            ),
            "title": str(record.get("title", ""))[:80],
            "question": str(record.get("question", "")),
            "request_id": str(record.get("request_id", ""))[:128],
            "created_at": parse_timestamp(str(record["created_at"])),
            "format": str(record.get("format", "markdown"))[:16],
            "markdown": str(record.get("markdown", "")),
            "object_key": (
                str(record["object_key"])[:512]
                if record.get("object_key") is not None
                else None
            ),
            "content_chars": int(record.get("content_chars") or 0),
            "evidence_count": int(record.get("evidence_count") or 0),
            "supported_claims": int(record.get("supported_claims") or 0),
            "unsupported_claims": int(record.get("unsupported_claims") or 0),
            "conflicts": int(record.get("conflicts") or 0),
        }
        with self.database.session_scope() as session:
            row = session.get(ReportRecord, str(record["id"]))
            if row is None:
                session.add(ReportRecord(id=str(record["id"]), **values))
            else:
                for key, value in values.items():
                    setattr(row, key, value)

    def get(self, report_id: str) -> dict[str, Any] | None:
        with self.database.session_scope() as session:
            row = session.get(ReportRecord, report_id)
            return self._to_record(row) if row is not None else None

    def list(
        self,
        limit: int | None = 200,
        offset: int = 0,
        *,
        request_id: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]:
        statement = select(ReportRecord).order_by(ReportRecord.seq.desc())
        if request_id:
            statement = statement.where(ReportRecord.request_id == request_id)
        if department_scoped:
            if department_id is None:
                statement = statement.where(ReportRecord.department_id.is_(None))
            else:
                statement = statement.where(
                    ReportRecord.department_id == department_id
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
        request_id: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        statement = select(func.count()).select_from(ReportRecord)
        if request_id:
            statement = statement.where(ReportRecord.request_id == request_id)
        if department_scoped:
            if department_id is None:
                statement = statement.where(ReportRecord.department_id.is_(None))
            else:
                statement = statement.where(
                    ReportRecord.department_id == department_id
                )
        with self.database.session_scope() as session:
            return int(session.scalar(statement) or 0)

    def prune(self, max_rows: int) -> None:
        if max_rows <= 0:
            return
        with self.database.session_scope() as session:
            cutoff = session.scalar(
                select(ReportRecord.seq)
                .order_by(ReportRecord.seq.desc())
                .offset(max_rows - 1)
                .limit(1)
            )
            if cutoff is not None:
                session.execute(
                    delete(ReportRecord).where(ReportRecord.seq < cutoff)
                )
