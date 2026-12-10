"""PostgreSQL models (Phase 1.1 / 1.2 / 1.4).

Phase 1.1 added the technical ``system_metadata`` table.  Phase 1.2 adds the
first business-adjacent persistence tables — ``tasks`` and ``reports`` — that
mirror the process-local stores in ``src/api/routes`` when the
``persistence.*_store`` switch is set to ``postgres``.  Phase 1.4 adds
``audit_logs``, the persistent tool-call audit ledger.  Phase 4.1 adds
``skill_approvals``, the persistent human-in-the-loop approval queue for
high-risk skill steps.

No other business table is part of these phases.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Identity,
    Integer,
    String,
    Text,
    UniqueConstraint,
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
    department_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("departments.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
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
    department_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("departments.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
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
    object_key: Mapped[str | None] = mapped_column(String(512), nullable=True)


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
    department_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("departments.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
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


class DepartmentRecord(Base):
    """Organisation unit used by RBAC / department isolation (Phase 1.6)."""

    __tablename__ = "departments"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    parent_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("departments.id", ondelete="SET NULL"),
        nullable=True,
    )
    path: Mapped[str] = mapped_column(
        String(512), nullable=False, default="", server_default=text("''"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )


class UserRecord(Base):
    """Local user account (Phase 1.6).

    ``password_hash`` is a stdlib ``scrypt`` digest; no plaintext password is
    ever stored.  ``is_superuser`` bypasses permission checks but not token
    validation.
    """

    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    username: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    email: Mapped[str | None] = mapped_column(String(255), nullable=True, unique=True)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    display_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default=text("''"),
    )
    department_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("departments.id", ondelete="SET NULL"),
        nullable=True,
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="active", server_default=text("'active'"),
    )
    is_superuser: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )
    last_login_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


class RoleRecord(Base):
    """Named role (admin / auditor / employee …)."""

    __tablename__ = "roles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''"),
    )
    is_system: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"),
    )


class PermissionRecord(Base):
    """Fine-grained permission code (resource:action)."""

    __tablename__ = "permissions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    code: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    resource: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''"),
    )


class RolePermissionRecord(Base):
    """Role → permission mapping."""

    __tablename__ = "role_permissions"

    role_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True,
    )
    permission_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("permissions.id", ondelete="CASCADE"),
        primary_key=True,
    )


class UserRoleRecord(Base):
    """User → role mapping."""

    __tablename__ = "user_roles"

    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True,
    )
    role_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True,
    )


class AuthSessionRecord(Base):
    """Opaque bearer token session.

    Only the SHA-256 hash of the token is stored; the raw token is returned to
    the client once at login/refresh.  ``revoked_at`` makes logout real and
    server-enforced.
    """

    __tablename__ = "auth_sessions"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("users.id", ondelete="CASCADE"), nullable=False,
        index=True,
    )
    token_hash: Mapped[str] = mapped_column(
        String(64), nullable=False, unique=True,
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    revoked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
    )


class SkillApprovalRecord(Base):
    """Persistent human-in-the-loop approval for a high-risk skill step (Phase 4.1).

    One row per ``(run_id, step_id)``.  The approval gate writes ``pending``
    before the high-risk capability runs and never executes the step until the
    row is ``approved``.  ``payload`` stores a redacted copy of the step inputs
    so an approver can review what would happen without seeing secrets.

    ``seq`` is a database-generated ordering key, mirroring the other
    persistence tables; the public approval id remains ``id`` (a UUID string).
    """

    __tablename__ = "skill_approvals"
    __table_args__ = (
        UniqueConstraint(
            "run_id", "step_id", name="uq_skill_approvals_run_step",
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    seq: Mapped[int] = mapped_column(
        BigInteger, Identity(always=False), nullable=False, unique=True,
    )
    department_id: Mapped[str | None] = mapped_column(
        String(36),
        ForeignKey("departments.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    run_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    skill: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[str] = mapped_column(
        String(32), nullable=False, default="", server_default=text("''"),
    )
    step_id: Mapped[str] = mapped_column(String(128), nullable=False)
    capability: Mapped[str] = mapped_column(String(64), nullable=False)
    risk_level: Mapped[str] = mapped_column(
        String(16), nullable=False, default="high", server_default=text("'high'"),
    )
    status: Mapped[str] = mapped_column(
        String(16),
        nullable=False,
        default="pending",
        server_default=text("'pending'"),
        index=True,
    )
    requested_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reason: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''"),
    )
    payload: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default=text("'{}'"),
    )
    decided_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    comment: Mapped[str] = mapped_column(
        Text, nullable=False, default="", server_default=text("''"),
    )
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )


__all__ = [
    "AuditRecord",
    "AuthSessionRecord",
    "DepartmentRecord",
    "PermissionRecord",
    "ReportRecord",
    "RolePermissionRecord",
    "RoleRecord",
    "SkillApprovalRecord",
    "SystemMetadata",
    "TaskRecord",
    "UserRecord",
    "UserRoleRecord",
]
