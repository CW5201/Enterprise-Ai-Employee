"""Tool-call audit persistence (Phase 1.4).

Every run produces an authoritative ``tool_calls`` ledger.  The routes mirror
that ledger here when ``AUDIT_STORE_BACKEND=postgres``; reads prefer PostgreSQL
and fall back to the process-local store on failure.

Records are stored as plain ``dict`` values so the API response models keep
their existing shape and Phase 1.4 introduces no response-contract change.

Phase 6.4 appends every new row to a SHA-256 hash chain (``prev_hash`` /
``record_hash``, see :mod:`src.core.audit_chain`).  The digest is computed over
the *persisted* projection, so verification reads exactly what the API serves.
"""

from __future__ import annotations

import json
from typing import Any, Protocol

from sqlalchemy import delete, func, select

from src.core.audit_chain import GENESIS_PREV_HASH, link_record
from src.db.database import Database, get_database
from src.db.models import AuditRecord
from src.db.repositories.task_repository import format_timestamp, parse_timestamp

__all__ = ["AuditRepository", "PostgresAuditRepository"]


class AuditRepository(Protocol):
    """Persistence contract used by the audit route."""

    def add_many(self, records: list[dict[str, Any]]) -> None: ...

    def get(self, audit_pk: str) -> dict[str, Any] | None: ...

    def chain_records(self) -> list[dict[str, Any]]: ...

    def list(
        self,
        limit: int | None = None,
        offset: int = 0,
        *,
        request_id: str | None = None,
        tool: str | None = None,
        ok: bool | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]: ...

    def count(
        self,
        *,
        request_id: str | None = None,
        tool: str | None = None,
        ok: bool | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int: ...

    def prune(self, max_rows: int) -> None: ...


class PostgresAuditRepository:
    """SQLAlchemy-backed :class:`AuditRepository`."""

    def __init__(self, database: Database | None = None) -> None:
        self._database = database

    @property
    def database(self) -> Database:
        return self._database or get_database()

    def _to_record(self, row: AuditRecord) -> dict[str, Any]:
        try:
            parsed_input = json.loads(row.input or "{}")
        except (TypeError, ValueError):
            parsed_input = {}
        if not isinstance(parsed_input, dict):
            parsed_input = {}
        return {
            "id": row.id,
            "seq": row.seq,
            "department_id": row.department_id,
            "request_id": row.request_id,
            "question": row.question,
            "tool": row.tool,
            "ok": row.ok,
            "error": row.error,
            "evidence_ref": row.evidence_ref,
            "duration_ms": row.duration_ms,
            "audit_id": row.audit_id,
            "input": parsed_input,
            "created_at": format_timestamp(row.created_at),
        }

    def _values(self, record: dict[str, Any]) -> dict[str, Any]:
        return {
            "department_id": (
                str(record["department_id"])
                if record.get("department_id") is not None
                else None
            ),
            "request_id": str(record.get("request_id", ""))[:128],
            "question": str(record.get("question", "")),
            "tool": str(record.get("tool", ""))[:64],
            "ok": bool(record.get("ok", False)),
            "error": record.get("error"),
            "evidence_ref": (
                str(record["evidence_ref"])[:256]
                if record.get("evidence_ref") is not None
                else None
            ),
            "duration_ms": record.get("duration_ms"),
            "audit_id": (
                str(record["audit_id"])[:128]
                if record.get("audit_id") is not None
                else None
            ),
            "input": json.dumps(
                record.get("input") or {}, ensure_ascii=False, default=str,
            ),
            "created_at": parse_timestamp(str(record["created_at"])),
        }

    def _chain_record(self, record_id: str, values: dict[str, Any]) -> dict[str, Any]:
        """Project persisted ``values`` back into the hashed record shape."""
        return {
            "id": record_id,
            "department_id": values.get("department_id"),
            "request_id": values.get("request_id", ""),
            "question": values.get("question", ""),
            "tool": values.get("tool", ""),
            "ok": values.get("ok", False),
            "error": values.get("error"),
            "evidence_ref": values.get("evidence_ref"),
            "duration_ms": values.get("duration_ms"),
            "audit_id": values.get("audit_id"),
            "input": json.loads(values.get("input") or "{}"),
            "created_at": format_timestamp(values["created_at"]),
        }

    def _head_hash(self, session: Any) -> str:
        last = session.scalar(
            select(AuditRecord.record_hash)
            .where(AuditRecord.record_hash.is_not(None))
            .order_by(AuditRecord.seq.desc())
            .limit(1)
        )
        return last or GENESIS_PREV_HASH

    def add_many(self, records: list[dict[str, Any]]) -> None:
        if not records:
            return
        with self.database.session_scope() as session:
            # Chain new rows onto the newest hashed row.  Legacy rows (no hash)
            # keep their empty link; the verifier reports them separately.
            chain_prev = self._head_hash(session)
            for record in records:
                values = self._values(record)
                row = session.get(AuditRecord, str(record["id"]))
                if row is None:
                    prev_hash, record_hash = link_record(
                        chain_prev, self._chain_record(str(record["id"]), values),
                    )
                    session.add(
                        AuditRecord(
                            id=str(record["id"]),
                            prev_hash=prev_hash,
                            record_hash=record_hash,
                            **values,
                        )
                    )
                    chain_prev = record_hash
                else:
                    # Audit rows are immutable in practice; keep the original
                    # chain link so later rows stay verifiable.
                    for key, value in values.items():
                        setattr(row, key, value)

    def get(self, audit_pk: str) -> dict[str, Any] | None:
        with self.database.session_scope() as session:
            row = session.get(AuditRecord, audit_pk)
            return self._to_record(row) if row is not None else None

    def chain_records(self) -> list[dict[str, Any]]:
        """Every ledger row oldest-first, including the chain columns."""
        with self.database.session_scope() as session:
            rows = session.scalars(
                select(AuditRecord).order_by(AuditRecord.seq.asc())
            ).all()
            records: list[dict[str, Any]] = []
            for row in rows:
                record = self._to_record(row)
                record["prev_hash"] = row.prev_hash
                record["record_hash"] = row.record_hash
                records.append(record)
            return records

    def list(
        self,
        limit: int | None = None,
        offset: int = 0,
        *,
        request_id: str | None = None,
        tool: str | None = None,
        ok: bool | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]:
        statement = select(AuditRecord).order_by(AuditRecord.seq.desc())
        if request_id:
            statement = statement.where(AuditRecord.request_id == request_id)
        if tool:
            statement = statement.where(AuditRecord.tool == tool)
        if ok is not None:
            statement = statement.where(AuditRecord.ok.is_(ok))
        if department_scoped:
            if department_id is None:
                statement = statement.where(AuditRecord.department_id.is_(None))
            else:
                statement = statement.where(
                    AuditRecord.department_id == department_id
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
        tool: str | None = None,
        ok: bool | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        statement = select(func.count()).select_from(AuditRecord)
        if request_id:
            statement = statement.where(AuditRecord.request_id == request_id)
        if tool:
            statement = statement.where(AuditRecord.tool == tool)
        if ok is not None:
            statement = statement.where(AuditRecord.ok.is_(ok))
        if department_scoped:
            if department_id is None:
                statement = statement.where(AuditRecord.department_id.is_(None))
            else:
                statement = statement.where(
                    AuditRecord.department_id == department_id
                )
        with self.database.session_scope() as session:
            return int(session.scalar(statement) or 0)

    def prune(self, max_rows: int) -> None:
        if max_rows <= 0:
            return
        with self.database.session_scope() as session:
            cutoff = session.scalar(
                select(AuditRecord.seq)
                .order_by(AuditRecord.seq.desc())
                .offset(max_rows - 1)
                .limit(1)
            )
            if cutoff is not None:
                session.execute(delete(AuditRecord).where(AuditRecord.seq < cutoff))
