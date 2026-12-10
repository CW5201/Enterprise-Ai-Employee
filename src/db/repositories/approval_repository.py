"""Persistent skill approval queue (Phase 4.1).

The approval gate needs to persist "a high-risk step is waiting for a human"
across requests and restarts.  This module exposes two interchangeable
repositories:

- :class:`PostgresApprovalRepository` — durable queue used when
  ``SKILLS_APPROVAL_STORE=postgres`` and PostgreSQL is configured;
- :class:`InMemoryApprovalRepository` — process-local queue for the default
  deployment and unit tests.

Both return plain ``dict`` records with ISO-8601 timestamps, matching the Task /
Report / Audit repositories so the API layer can project them without any
database-specific dependency.
"""

from __future__ import annotations

import json
import threading
from datetime import UTC, datetime
from typing import Any, Protocol

from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from src.db.database import Database, get_database
from src.db.models import SkillApprovalRecord
from src.db.repositories.task_repository import format_timestamp, parse_timestamp

__all__ = [
    "ApprovalRepository",
    "InMemoryApprovalRepository",
    "PostgresApprovalRepository",
]

_VALID_STATUSES = ("pending", "approved", "rejected", "expired")


def _as_datetime(value: Any) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return parse_timestamp(str(value))


def _parse_payload(value: str | None) -> dict[str, Any]:
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


class ApprovalRepository(Protocol):
    """Persistence contract used by the approval queue."""

    def create(self, record: dict[str, Any]) -> dict[str, Any]: ...

    def get(self, approval_id: str) -> dict[str, Any] | None: ...

    def find_run_step(
        self, run_id: str, step_id: str,
    ) -> dict[str, Any] | None: ...

    def list(
        self,
        limit: int | None = 200,
        offset: int = 0,
        *,
        status: str | None = None,
        run_id: str | None = None,
        skill: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]: ...

    def count(
        self,
        *,
        status: str | None = None,
        run_id: str | None = None,
        skill: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int: ...

    def decide(
        self,
        approval_id: str,
        *,
        status: str,
        decided_by: str,
        comment: str = "",
        decided_at: datetime | None = None,
    ) -> dict[str, Any] | None: ...

    def expire_due(self, now: datetime) -> int: ...


class PostgresApprovalRepository:
    """SQLAlchemy-backed :class:`ApprovalRepository`."""

    def __init__(self, database: Database | None = None) -> None:
        self._database = database

    @property
    def database(self) -> Database:
        return self._database or get_database()

    def _to_record(self, row: SkillApprovalRecord) -> dict[str, Any]:
        return {
            "id": row.id,
            "seq": row.seq,
            "department_id": row.department_id,
            "run_id": row.run_id,
            "skill": row.skill,
            "version": row.version,
            "step_id": row.step_id,
            "capability": row.capability,
            "risk_level": row.risk_level,
            "status": row.status,
            "requested_by": row.requested_by,
            "reason": row.reason,
            "payload": _parse_payload(row.payload),
            "decided_by": row.decided_by,
            "decided_at": (
                format_timestamp(row.decided_at) if row.decided_at else None
            ),
            "comment": row.comment,
            "expires_at": (
                format_timestamp(row.expires_at) if row.expires_at else None
            ),
            "created_at": format_timestamp(row.created_at),
        }

    def _values(self, record: dict[str, Any]) -> dict[str, Any]:
        return {
            "department_id": (
                str(record["department_id"])
                if record.get("department_id") is not None
                else None
            ),
            "run_id": str(record.get("run_id", ""))[:128],
            "skill": str(record.get("skill", ""))[:128],
            "version": str(record.get("version", ""))[:32],
            "step_id": str(record.get("step_id", ""))[:128],
            "capability": str(record.get("capability", ""))[:64],
            "risk_level": str(record.get("risk_level", "high"))[:16],
            "status": str(record.get("status", "pending"))[:16],
            "requested_by": (
                str(record["requested_by"])[:128]
                if record.get("requested_by") is not None
                else None
            ),
            "reason": str(record.get("reason", "")),
            "payload": json.dumps(
                record.get("payload") or {}, ensure_ascii=False, default=str,
            ),
            "decided_by": (
                str(record["decided_by"])[:128]
                if record.get("decided_by") is not None
                else None
            ),
            "decided_at": _as_datetime(record.get("decided_at")),
            "comment": str(record.get("comment", "")),
            "expires_at": _as_datetime(record.get("expires_at")),
            "created_at": _as_datetime(record["created_at"]),
        }

    def create(self, record: dict[str, Any]) -> dict[str, Any]:
        values = self._values(record)
        try:
            with self.database.session_scope() as session:
                session.add(SkillApprovalRecord(id=str(record["id"]), **values))
        except IntegrityError:
            # A concurrent request queued the same (run_id, step_id) first;
            # reuse that row so one step never creates two approvals.
            existing = self.find_run_step(values["run_id"], values["step_id"])
            if existing is not None:
                return existing
            raise
        created = self.get(str(record["id"]))
        if created is None:  # pragma: no cover - defensive
            raise RuntimeError("approval row vanished after insert")
        return created

    def get(self, approval_id: str) -> dict[str, Any] | None:
        with self.database.session_scope() as session:
            row = session.get(SkillApprovalRecord, approval_id)
            return self._to_record(row) if row is not None else None

    def find_run_step(
        self, run_id: str, step_id: str,
    ) -> dict[str, Any] | None:
        statement = select(SkillApprovalRecord).where(
            SkillApprovalRecord.run_id == run_id,
            SkillApprovalRecord.step_id == step_id,
        )
        with self.database.session_scope() as session:
            row = session.scalars(statement.limit(1)).first()
            return self._to_record(row) if row is not None else None

    def list(
        self,
        limit: int | None = 200,
        offset: int = 0,
        *,
        status: str | None = None,
        run_id: str | None = None,
        skill: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]:
        statement = select(SkillApprovalRecord).order_by(
            SkillApprovalRecord.seq.desc(),
        )
        if status:
            statement = statement.where(SkillApprovalRecord.status == status)
        if run_id:
            statement = statement.where(SkillApprovalRecord.run_id == run_id)
        if skill:
            statement = statement.where(SkillApprovalRecord.skill == skill)
        if department_scoped:
            if department_id is None:
                statement = statement.where(
                    SkillApprovalRecord.department_id.is_(None)
                )
            else:
                statement = statement.where(
                    SkillApprovalRecord.department_id == department_id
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
        run_id: str | None = None,
        skill: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        statement = select(func.count()).select_from(SkillApprovalRecord)
        if status:
            statement = statement.where(SkillApprovalRecord.status == status)
        if run_id:
            statement = statement.where(SkillApprovalRecord.run_id == run_id)
        if skill:
            statement = statement.where(SkillApprovalRecord.skill == skill)
        if department_scoped:
            if department_id is None:
                statement = statement.where(
                    SkillApprovalRecord.department_id.is_(None)
                )
            else:
                statement = statement.where(
                    SkillApprovalRecord.department_id == department_id
                )
        with self.database.session_scope() as session:
            return int(session.scalar(statement) or 0)

    def decide(
        self,
        approval_id: str,
        *,
        status: str,
        decided_by: str,
        comment: str = "",
        decided_at: datetime | None = None,
    ) -> dict[str, Any] | None:
        if status not in ("approved", "rejected"):
            raise ValueError(f"invalid decision status: {status!r}")
        moment = decided_at or datetime.now(UTC)
        with self.database.session_scope() as session:
            row = session.scalars(
                select(SkillApprovalRecord)
                .where(SkillApprovalRecord.id == approval_id)
                .with_for_update()
            ).first()
            if row is None:
                return None
            if row.status == "pending":
                row.status = status
                row.decided_by = decided_by[:128]
                row.decided_at = moment
                row.comment = comment
            return self._to_record(row)

    def expire_due(self, now: datetime) -> int:
        with self.database.session_scope() as session:
            rows = session.scalars(
                select(SkillApprovalRecord)
                .where(
                    SkillApprovalRecord.status == "pending",
                    SkillApprovalRecord.expires_at.is_not(None),
                    SkillApprovalRecord.expires_at <= now,
                )
                .with_for_update()
            ).all()
            count = 0
            for row in rows:
                row.status = "expired"
                row.decided_at = now
                count += 1
            return count

    def prune(self, max_rows: int) -> None:
        """Keep at most ``max_rows`` decided rows (pending rows are never cut)."""
        if max_rows <= 0:
            return
        with self.database.session_scope() as session:
            cutoff = session.scalar(
                select(SkillApprovalRecord.seq)
                .where(SkillApprovalRecord.status != "pending")
                .order_by(SkillApprovalRecord.seq.desc())
                .offset(max_rows - 1)
                .limit(1)
            )
            if cutoff is not None:
                session.execute(
                    delete(SkillApprovalRecord).where(
                        SkillApprovalRecord.seq < cutoff,
                        SkillApprovalRecord.status != "pending",
                    )
                )


class InMemoryApprovalRepository:
    """Process-local :class:`ApprovalRepository` (default deployment / tests)."""

    def __init__(self) -> None:
        self._rows: dict[str, dict[str, Any]] = {}
        self._seq = 0
        self._lock = threading.RLock()

    def _copy(self, row: dict[str, Any]) -> dict[str, Any]:
        clone = dict(row)
        clone["payload"] = dict(row.get("payload") or {})
        return clone

    def create(self, record: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            existing = self._find_locked(
                str(record.get("run_id", "")), str(record.get("step_id", "")),
            )
            if existing is not None:
                return self._copy(existing)
            self._seq += 1
            row = {
                "id": str(record["id"]),
                "seq": self._seq,
                "department_id": record.get("department_id"),
                "run_id": str(record.get("run_id", "")),
                "skill": str(record.get("skill", "")),
                "version": str(record.get("version", "")),
                "step_id": str(record.get("step_id", "")),
                "capability": str(record.get("capability", "")),
                "risk_level": str(record.get("risk_level", "high")),
                "status": str(record.get("status", "pending")),
                "requested_by": record.get("requested_by"),
                "reason": str(record.get("reason", "")),
                "payload": dict(record.get("payload") or {}),
                "decided_by": record.get("decided_by"),
                "decided_at": record.get("decided_at"),
                "comment": str(record.get("comment", "")),
                "expires_at": record.get("expires_at"),
                "created_at": str(record["created_at"]),
            }
            self._rows[row["id"]] = row
            return self._copy(row)

    def _find_locked(
        self, run_id: str, step_id: str,
    ) -> dict[str, Any] | None:
        for row in self._rows.values():
            if row["run_id"] == run_id and row["step_id"] == step_id:
                return row
        return None

    def get(self, approval_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._rows.get(approval_id)
            return self._copy(row) if row is not None else None

    def find_run_step(
        self, run_id: str, step_id: str,
    ) -> dict[str, Any] | None:
        with self._lock:
            row = self._find_locked(run_id, step_id)
            return self._copy(row) if row is not None else None

    def list(
        self,
        limit: int | None = 200,
        offset: int = 0,
        *,
        status: str | None = None,
        run_id: str | None = None,
        skill: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> list[dict[str, Any]]:
        with self._lock:
            rows = sorted(
                self._rows.values(), key=lambda row: row["seq"], reverse=True,
            )
            selected: list[dict[str, Any]] = []
            for row in rows:
                if status and row["status"] != status:
                    continue
                if run_id and row["run_id"] != run_id:
                    continue
                if skill and row["skill"] != skill:
                    continue
                if department_scoped and row.get("department_id") != department_id:
                    continue
                selected.append(self._copy(row))
        if offset:
            selected = selected[offset:]
        if limit is not None:
            selected = selected[:limit]
        return selected

    def count(
        self,
        *,
        status: str | None = None,
        run_id: str | None = None,
        skill: str | None = None,
        department_id: str | None = None,
        department_scoped: bool = False,
    ) -> int:
        return len(
            self.list(
                limit=None,
                status=status,
                run_id=run_id,
                skill=skill,
                department_id=department_id,
                department_scoped=department_scoped,
            )
        )

    def decide(
        self,
        approval_id: str,
        *,
        status: str,
        decided_by: str,
        comment: str = "",
        decided_at: datetime | None = None,
    ) -> dict[str, Any] | None:
        if status not in ("approved", "rejected"):
            raise ValueError(f"invalid decision status: {status!r}")
        moment = format_timestamp(decided_at or datetime.now(UTC))
        with self._lock:
            row = self._rows.get(approval_id)
            if row is None:
                return None
            if row["status"] == "pending":
                row["status"] = status
                row["decided_by"] = decided_by[:128]
                row["decided_at"] = moment
                row["comment"] = comment
            return self._copy(row)

    def expire_due(self, now: datetime) -> int:
        moment = format_timestamp(now)
        now_text = moment
        count = 0
        with self._lock:
            for row in self._rows.values():
                if row["status"] != "pending" or not row.get("expires_at"):
                    continue
                if str(row["expires_at"]) <= now_text:
                    row["status"] = "expired"
                    row["decided_at"] = moment
                    count += 1
        return count
