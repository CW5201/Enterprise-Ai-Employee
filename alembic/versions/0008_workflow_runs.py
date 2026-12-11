"""Resumable workflows + event log (Phase 4.2).

Creates ``workflow_runs`` and ``workflow_events``.  Runs carry the LangGraph
checkpoint thread id, current status and JSON inputs / results so a
``waiting_approval`` run can be resumed after a restart.  ``idempotency_key`` is
unique so the same request cannot produce a second run (and therefore cannot
produce a second side effect).  Events form an append-only, traceable log.

Revision ID: 0008_workflow_runs
Revises: 0007_skill_approvals
Create Date: 2026-12-11
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_workflow_runs"
down_revision: str | None = "0007_skill_approvals"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "workflow_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "seq", sa.BigInteger(), sa.Identity(always=False), nullable=False,
        ),
        sa.Column("department_id", sa.String(length=36), nullable=True),
        sa.Column("workflow_key", sa.String(length=128), nullable=False),
        sa.Column(
            "workflow_name", sa.String(length=128), nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "definition_version", sa.Integer(), nullable=False,
            server_default=sa.text("1"),
        ),
        sa.Column(
            "status", sa.String(length=24), nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("current_step", sa.String(length=128), nullable=True),
        sa.Column("thread_id", sa.String(length=128), nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=True),
        sa.Column("retry_of", sa.String(length=36), nullable=True),
        sa.Column(
            "inputs", sa.Text(), nullable=False, server_default=sa.text("'{}'"),
        ),
        sa.Column(
            "results", sa.Text(), nullable=False, server_default=sa.text("'{}'"),
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("requested_by", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name=op.f("fk_workflow_runs_department_id_departments"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workflow_runs")),
        sa.UniqueConstraint("seq", name=op.f("uq_workflow_runs_seq")),
        sa.UniqueConstraint(
            "idempotency_key", name=op.f("uq_workflow_runs_idempotency_key"),
        ),
    )
    op.create_index(
        op.f("ix_workflow_runs_department_id"),
        "workflow_runs",
        ["department_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_workflow_runs_workflow_key"),
        "workflow_runs",
        ["workflow_key"],
        unique=False,
    )
    op.create_index(
        op.f("ix_workflow_runs_status"),
        "workflow_runs",
        ["status"],
        unique=False,
    )
    op.create_index(
        op.f("ix_workflow_runs_thread_id"),
        "workflow_runs",
        ["thread_id"],
        unique=False,
    )

    op.create_table(
        "workflow_events",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "seq", sa.BigInteger(), sa.Identity(always=False), nullable=False,
        ),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("step_id", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=24), nullable=True),
        sa.Column(
            "data", sa.Text(), nullable=False, server_default=sa.text("'{}'"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["workflow_runs.id"],
            name=op.f("fk_workflow_events_run_id_workflow_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_workflow_events")),
        sa.UniqueConstraint("seq", name=op.f("uq_workflow_events_seq")),
    )
    op.create_index(
        op.f("ix_workflow_events_run_id"),
        "workflow_events",
        ["run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_workflow_events_type"),
        "workflow_events",
        ["type"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_workflow_events_type"), table_name="workflow_events",
    )
    op.drop_index(
        op.f("ix_workflow_events_run_id"), table_name="workflow_events",
    )
    op.drop_table("workflow_events")
    op.drop_index(
        op.f("ix_workflow_runs_thread_id"), table_name="workflow_runs",
    )
    op.drop_index(
        op.f("ix_workflow_runs_status"), table_name="workflow_runs",
    )
    op.drop_index(
        op.f("ix_workflow_runs_workflow_key"), table_name="workflow_runs",
    )
    op.drop_index(
        op.f("ix_workflow_runs_department_id"), table_name="workflow_runs",
    )
    op.drop_table("workflow_runs")
