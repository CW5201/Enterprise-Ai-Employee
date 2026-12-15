"""Task-ified Evaluation Center runs (Phase 6.5).

Creates two tables:

- ``evaluation_runs``  one row per requested run: system, dataset, status,
  progress counters, aggregate summary and timestamps;
- ``evaluation_cases`` one row per scored benchmark task, cascading with its
  run, so failure cases can be paged without loading the whole result set.

Both are scoped by ``department_id`` (nullable, like the other business
tables).  ``summary`` / ``expected`` / ``predicted`` / ``errors`` are JSON text
and are PII-redacted by the executor before they reach the repository.

Revision ID: 0011_evaluation_runs
Revises: 0010_audit_hash_chain
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011_evaluation_runs"
down_revision: str | None = "0010_audit_hash_chain"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "evaluation_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "seq", sa.BigInteger(), sa.Identity(always=False), nullable=False,
        ),
        sa.Column("department_id", sa.String(length=36), nullable=True),
        sa.Column("system", sa.String(length=64), nullable=False),
        sa.Column(
            "kind", sa.String(length=16), nullable=False,
            server_default=sa.text("'system'"),
        ),
        sa.Column("dataset", sa.String(length=512), nullable=False),
        sa.Column(
            "status", sa.String(length=24), nullable=False,
            server_default=sa.text("'queued'"),
        ),
        sa.Column(
            "offline", sa.Boolean(), nullable=False,
            server_default=sa.text("true"),
        ),
        sa.Column(
            "task_limit", sa.Integer(), nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "total_tasks", sa.Integer(), nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "completed_tasks", sa.Integer(), nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "failed_tasks", sa.Integer(), nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "summary", sa.Text(), nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("requested_by", sa.String(length=128), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name=op.f("fk_evaluation_runs_department_id_departments"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_runs")),
        sa.UniqueConstraint("seq", name=op.f("uq_evaluation_runs_seq")),
    )
    op.create_index(
        op.f("ix_evaluation_runs_department_id"),
        "evaluation_runs",
        ["department_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evaluation_runs_system"),
        "evaluation_runs",
        ["system"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evaluation_runs_status"),
        "evaluation_runs",
        ["status"],
        unique=False,
    )

    op.create_table(
        "evaluation_cases",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "seq", sa.BigInteger(), sa.Identity(always=False), nullable=False,
        ),
        sa.Column("run_id", sa.String(length=36), nullable=False),
        sa.Column("case_index", sa.Integer(), nullable=False),
        sa.Column("task_id", sa.String(length=128), nullable=False),
        sa.Column("task_type", sa.String(length=64), nullable=True),
        sa.Column("difficulty", sa.String(length=16), nullable=True),
        sa.Column(
            "success", sa.Boolean(), nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "route_correct", sa.Boolean(), nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("tool_f1", sa.Float(), nullable=True),
        sa.Column(
            "answer_exact", sa.Boolean(), nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "any_error", sa.Boolean(), nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column(
            "failure_categories", sa.Text(), nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column(
            "expected", sa.Text(), nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column(
            "predicted", sa.Text(), nullable=False,
            server_default=sa.text("'{}'"),
        ),
        sa.Column(
            "errors", sa.Text(), nullable=False,
            server_default=sa.text("'[]'"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id"],
            ["evaluation_runs.id"],
            name=op.f("fk_evaluation_cases_run_id_evaluation_runs"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_evaluation_cases")),
        sa.UniqueConstraint("seq", name=op.f("uq_evaluation_cases_seq")),
    )
    op.create_index(
        op.f("ix_evaluation_cases_run_id"),
        "evaluation_cases",
        ["run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_evaluation_cases_task_id"),
        "evaluation_cases",
        ["task_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_evaluation_cases_task_id"), table_name="evaluation_cases",
    )
    op.drop_index(
        op.f("ix_evaluation_cases_run_id"), table_name="evaluation_cases",
    )
    op.drop_table("evaluation_cases")
    op.drop_index(
        op.f("ix_evaluation_runs_status"), table_name="evaluation_runs",
    )
    op.drop_index(
        op.f("ix_evaluation_runs_system"), table_name="evaluation_runs",
    )
    op.drop_index(
        op.f("ix_evaluation_runs_department_id"), table_name="evaluation_runs",
    )
    op.drop_table("evaluation_runs")
