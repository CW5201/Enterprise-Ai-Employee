"""PostgreSQL models (Phase 1.1 / 1.2 / 1.4).

Phase 1.1 added the technical ``system_metadata`` table.  Phase 1.2 adds the
first business-adjacent persistence tables — ``tasks`` and ``reports`` — that
mirror the process-local stores in ``src/api/routes`` when the
``persistence.*_store`` switch is set to ``postgres``.  Phase 1.4 adds
``audit_logs``, the persistent tool-call audit ledger.

No other business table is part of these phases.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    Identity,
    Integer,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from src.db.base import Base


class SystemMetadata(Base):
    """Key/value operational metadata (migration + diagnostics smoke table)."""

    __tablename__ = "system_metadata"

    key: Mapped[str] = mapped_column(String(128), primary_key=True)
    value: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''"),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )


class TaskRecord(Base):
    """Persisted task history row (mirror of the in-memory task store).

    ``seq`` is a database-generated ordering key; the public task id remains
    ``id`` (a UUID string) so the API contract is unchanged.
    """

    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    seq: Mapped[int] = mapped_column(
        BigInteger, Identity(always=False), nullable=False, unique=True,
    )
    question: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False)
    route: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=text("''"),
    )
    answer: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)


class ReportRecord(Base):
    """Persisted report metadata + Markdown body.

    Large binary assets are out of scope for Phase 1.2; the Markdown body is
    stored directly so a restart can still serve detail and download.
    """

    __tablename__ = "reports"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    seq: Mapped[int] = mapped_column(
        BigInteger, Identity(always=False), nullable=False, unique=True,
    )
    title: Mapped[str] = mapped_column(String(80), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False)
    request_id: Mapped[str] = mapped_column(
        String(128), nullable=False, index=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    format: Mapped[str] = mapped_column(
        String(16), nullable=False, default="markdown",
        server_default=text("'markdown'"),
    )
    markdown: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''"),
    )
    content_chars: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    evidence_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    supported_claims: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    unsupported_claims: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    conflicts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )


class AuditRecord(Base):
    """Persisted tool-call audit row (Phase 1.4).

    One row per tool invocation from the authoritative ``tool_calls`` ledger
    that every run produces.  ``input`` is stored as JSON text and already
    passes through the same response redaction as the chat endpoints, so raw
    SQL rows / chunk bodies are never persisted here.
    """

    __tablename__ = "audit_logs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    seq: Mapped[int] = mapped_column(
        BigInteger, Identity(always=False), nullable=False, unique=True,
    )
    request_id: Mapped[str] = mapped_column(
        String(128), nullable=False, index=True,
    )
    question: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''"),
    )
    tool: Mapped[str] = mapped_column(String(64), nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    evidence_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    audit_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    input: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default=text("'{}'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )


__all__ = ["AuditRecord", "ReportRecord", "SystemMetadata", "TaskRecord"]
