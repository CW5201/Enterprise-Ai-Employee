"""PostgreSQL models (Phase 1.1 / 1.2 / 1.4).

Phase 1.1 added the technical ``system_metadata`` table.  Phase 1.2 adds the
first business-adjacent persistence tables — ``tasks`` and ``reports`` — that
mirror the process-local stores in ``src/api/routes`` when the
``persistence.*_store`` switch is set to ``postgres``.  Phase 1.4 adds
``audit_logs``, the persistent tool-call audit ledger.  Phase 4.1 adds
``skill_approvals``, the persistent human-in-the-loop approval queue for
high-risk skill steps.  Phase 4.2 adds ``workflow_runs`` / ``workflow_events``
for resumable LangGraph workflows and their traceable event log.  Phase 6.5
adds ``evaluation_runs`` / ``evaluation_cases`` for task-ified Evaluation
Center runs.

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
    # Phase 6.4: tamper-evident chain.  ``None`` marks a row written before
    # the feature existed (legacy) so verification can skip it honestly.
    prev_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    record_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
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


class WorkflowRunRecord(Base):
    """Persisted workflow run + point-in-time status (Phase 4.2).

    One row per started run.  ``thread_id`` is the LangGraph checkpoint thread
    (equal to ``id`` for a normal run) so a run can be resumed with
    ``Command(resume=...)``.  ``idempotency_key`` is unique (multiple NULLs are
    allowed) so re-submitting the same request cannot create a second run.

    ``inputs`` / ``results`` are JSON text, mirroring the other persistence
    tables; ``results`` holds each workflow step's skill run result.
    """

    __tablename__ = "workflow_runs"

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
    workflow_key: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    workflow_name: Mapped[str] = mapped_column(
        String(128), nullable=False, default="", server_default=text("''"),
    )
    definition_version: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1"),
    )
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="pending",
        server_default=text("'pending'"), index=True,
    )
    current_step: Mapped[str | None] = mapped_column(String(128), nullable=True)
    thread_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    idempotency_key: Mapped[str | None] = mapped_column(
        String(200), nullable=True, unique=True,
    )
    retry_of: Mapped[str | None] = mapped_column(String(36), nullable=True)
    inputs: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default=text("'{}'"),
    )
    results: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default=text("'{}'"),
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


class WorkflowEventRecord(Base):
    """Append-only event log for one workflow run (Phase 4.2).

    Events make every transition traceable: start, approval wait, resume,
    step success / failure, cancellation and retry.  ``data`` is redacted JSON.
    """

    __tablename__ = "workflow_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    seq: Mapped[int] = mapped_column(
        BigInteger, Identity(always=False), nullable=False, unique=True,
    )
    run_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("workflow_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    step_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str | None] = mapped_column(String(24), nullable=True)
    data: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default=text("'{}'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )


class ModelCallRecord(Base):
    """One persisted LLM call (Phase 5.2).

    Written by the trace usage sink attached to ``UsageLedger``.  Only usage
    metadata is stored — never the prompt or completion body.  ``cost_usd`` is
    computed from the configured per-model prices; ``estimated_tokens`` marks
    rows whose provider did not return a real ``usage`` object.
    """

    __tablename__ = "model_calls"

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
        String(128), nullable=False, default="", server_default=text("''"),
        index=True,
    )
    task: Mapped[str | None] = mapped_column(String(200), nullable=True, index=True)
    node: Mapped[str | None] = mapped_column(String(128), nullable=True)
    model: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    provider: Mapped[str] = mapped_column(
        String(64), nullable=False, default="", server_default=text("''"),
    )
    prompt_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    completion_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    total_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    cost_usd: Mapped[float] = mapped_column(
        Float, nullable=False, default=0.0, server_default=text("0"),
    )
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    attempts: Mapped[int] = mapped_column(
        Integer, nullable=False, default=1, server_default=text("1"),
    )
    fallback_from: Mapped[str | None] = mapped_column(String(128), nullable=True)
    offline: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"),
    )
    estimated_tokens: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )


class ToolInvocationRecord(Base):
    """One persisted tool invocation (Phase 5.2).

    The audit route already keeps a redacted tool ledger; this table adds the
    task-trace join keys (``request_id`` / ``task`` / ``department_id``) and a
    stable ``audit_id`` link so a trace can show tools alongside model calls.
    """

    __tablename__ = "tool_invocations"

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
        String(128), nullable=False, default="", server_default=text("''"),
        index=True,
    )
    task: Mapped[str | None] = mapped_column(String(200), nullable=True)
    tool: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    duration_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    audit_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    evidence_ref: Mapped[str | None] = mapped_column(String(256), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )


class TaskEventRecord(Base):
    """Append-only task / node lifecycle event (Phase 5.2).

    ``data`` is a small, redacted JSON object (status, route, latency, counts).
    Raw prompts and answers are deliberately not stored here.
    """

    __tablename__ = "task_events"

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
        String(128), nullable=False, default="", server_default=text("''"),
        index=True,
    )
    task: Mapped[str | None] = mapped_column(String(200), nullable=True)
    type: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    node: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    data: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default=text("'{}'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )


class EvaluationRunRecord(Base):
    """One task-ified Evaluation Center run (Phase 6.5).

    A run executes a Phase 5 *system* over the enterprise benchmark in a
    background thread.  ``summary`` stores the aggregate produced by
    :func:`src.evaluation.enterprise_metrics.summarise`; per-task results live
    in :class:`EvaluationCaseRecord` so failure cases can be paged without
    loading every result.
    """

    __tablename__ = "evaluation_runs"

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
    system: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False, default="system", server_default=text("'system'"),
    )
    dataset: Mapped[str] = mapped_column(String(512), nullable=False)
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="queued", server_default=text("'queued'"),
        index=True,
    )
    offline: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true"),
    )
    task_limit: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    total_tasks: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    completed_tasks: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    failed_tasks: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0"),
    )
    summary: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default=text("'{}'"),
    )
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    requested_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )
    started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True,
    )


class EvaluationCaseRecord(Base):
    """One scored task inside an Evaluation Center run (Phase 6.5).

    ``expected`` / ``predicted`` / ``errors`` are JSON text and are already
    PII-redacted by the executor.  ``success`` mirrors ``task_success`` from
    :mod:`src.evaluation.enterprise_metrics`, so ``failed_only=True`` is a
    simple indexed filter.
    """

    __tablename__ = "evaluation_cases"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    seq: Mapped[int] = mapped_column(
        BigInteger, Identity(always=False), nullable=False, unique=True,
    )
    run_id: Mapped[str] = mapped_column(
        String(36),
        ForeignKey("evaluation_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    case_index: Mapped[int] = mapped_column(Integer, nullable=False)
    task_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    task_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    difficulty: Mapped[str | None] = mapped_column(String(16), nullable=True)
    success: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"),
    )
    route_correct: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"),
    )
    tool_f1: Mapped[float | None] = mapped_column(Float, nullable=True)
    answer_exact: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"),
    )
    any_error: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false"),
    )
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    failure_categories: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default=text("'[]'"),
    )
    expected: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default=text("'{}'"),
    )
    predicted: Mapped[str] = mapped_column(
        Text, nullable=False, default="{}", server_default=text("'{}'"),
    )
    errors: Mapped[str] = mapped_column(
        Text, nullable=False, default="[]", server_default=text("'[]'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False,
    )


__all__ = [
    "AuditRecord",
    "AuthSessionRecord",
    "DepartmentRecord",
    "EvaluationCaseRecord",
    "EvaluationRunRecord",
    "ModelCallRecord",
    "PermissionRecord",
    "ReportRecord",
    "RolePermissionRecord",
    "RoleRecord",
    "SkillApprovalRecord",
    "SystemMetadata",
    "TaskEventRecord",
    "TaskRecord",
    "ToolInvocationRecord",
    "UserRecord",
    "UserRoleRecord",
    "WorkflowEventRecord",
    "WorkflowRunRecord",
]
