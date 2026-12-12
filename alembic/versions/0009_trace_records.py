"""Agent trace records: model calls, tool invocations, task events (Phase 5.2).

Creates three append-only tables behind the Agent Trace / cost API:

- ``model_calls``      one row per LLM call (tokens, cost, latency, fallback);
- ``tool_invocations`` one row per tool call (ok/error/duration/audit link);
- ``task_events``      lifecycle / node events for one task or workflow run.

Records are scoped by ``department_id`` (nullable, like the other business
tables) and indexed by ``request_id`` so a task trace can be reconstructed in
one query per table.  ``seq`` is a database-generated ordering key.

Revision ID: 0009_trace_records
Revises: 0008_workflow_runs
Create Date: 2026-12-11
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_trace_records"
down_revision: str | None = "0008_workflow_runs"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "model_calls",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "seq", sa.BigInteger(), sa.Identity(always=False), nullable=False,
        ),
        sa.Column("department_id", sa.String(length=36), nullable=True),
        sa.Column(
            "request_id", sa.String(length=128), nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("task", sa.String(length=200), nullable=True),
        sa.Column("node", sa.String(length=128), nullable=True),
        sa.Column("model", sa.String(length=128), nullable=False),
        sa.Column(
            "provider", sa.String(length=64), nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "prompt_tokens", sa.Integer(), nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "completion_tokens", sa.Integer(), nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "total_tokens", sa.Integer(), nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "cost_usd", sa.Float(), nullable=False, server_default=sa.text("0"),
        ),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column(
            "attempts", sa.Integer(), nullable=False, server_default=sa.text("1"),
        ),
        sa.Column("fallback_from", sa.String(length=128), nullable=True),
        sa.Column(
            "offline", sa.Boolean(), nullable=False, server_default=sa.text("false"),
        ),
        sa.Column(
            "estimated_tokens", sa.Boolean(), nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name=op.f("fk_model_calls_department_id_departments"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_model_calls")),
        sa.UniqueConstraint("seq", name=op.f("uq_model_calls_seq")),
    )
    op.create_index(
        op.f("ix_model_calls_department_id"),
        "model_calls",
        ["department_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_model_calls_request_id"),
        "model_calls",
        ["request_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_model_calls_model"), "model_calls", ["model"], unique=False,
    )
    op.create_index(
        op.f("ix_model_calls_task"), "model_calls", ["task"], unique=False,
    )

    op.create_table(
        "tool_invocations",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "seq", sa.BigInteger(), sa.Identity(always=False), nullable=False,
        ),
        sa.Column("department_id", sa.String(length=36), nullable=True),
        sa.Column(
            "request_id", sa.String(length=128), nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("task", sa.String(length=200), nullable=True),
        sa.Column("tool", sa.String(length=128), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("duration_ms", sa.Float(), nullable=True),
        sa.Column("audit_id", sa.String(length=128), nullable=True),
        sa.Column("evidence_ref", sa.String(length=256), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name=op.f("fk_tool_invocations_department_id_departments"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tool_invocations")),
        sa.UniqueConstraint("seq", name=op.f("uq_tool_invocations_seq")),
    )
    op.create_index(
        op.f("ix_tool_invocations_department_id"),
        "tool_invocations",
        ["department_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_tool_invocations_request_id"),
        "tool_invocations",
        ["request_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_tool_invocations_tool"),
        "tool_invocations",
        ["tool"],
        unique=False,
    )

    op.create_table(
        "task_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "seq", sa.BigInteger(), sa.Identity(always=False), nullable=False,
        ),
        sa.Column("department_id", sa.String(length=36), nullable=True),
        sa.Column(
            "request_id", sa.String(length=128), nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("task", sa.String(length=200), nullable=True),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("node", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=True),
        sa.Column(
            "data", sa.Text(), nullable=False, server_default=sa.text("'{}'"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name=op.f("fk_task_events_department_id_departments"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_task_events")),
        sa.UniqueConstraint("seq", name=op.f("uq_task_events_seq")),
    )
    op.create_index(
        op.f("ix_task_events_department_id"),
        "task_events",
        ["department_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_task_events_request_id"),
        "task_events",
        ["request_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_task_events_type"), "task_events", ["type"], unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_task_events_type"), table_name="task_events")
    op.drop_index(op.f("ix_task_events_request_id"), table_name="task_events")
    op.drop_index(op.f("ix_task_events_department_id"), table_name="task_events")
    op.drop_table("task_events")

    op.drop_index(
        op.f("ix_tool_invocations_tool"), table_name="tool_invocations",
    )
    op.drop_index(
        op.f("ix_tool_invocations_request_id"), table_name="tool_invocations",
    )
    op.drop_index(
        op.f("ix_tool_invocations_department_id"), table_name="tool_invocations",
    )
    op.drop_table("tool_invocations")

    op.drop_index(op.f("ix_model_calls_task"), table_name="model_calls")
    op.drop_index(op.f("ix_model_calls_model"), table_name="model_calls")
    op.drop_index(op.f("ix_model_calls_request_id"), table_name="model_calls")
    op.drop_index(op.f("ix_model_calls_department_id"), table_name="model_calls")
    op.drop_table("model_calls")
