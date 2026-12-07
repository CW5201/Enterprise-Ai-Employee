"""Task / Report persistence (Phase 1.2).

Creates the ``tasks`` and ``reports`` tables that mirror the in-memory stores
when ``TASK_STORE_BACKEND`` / ``REPORT_STORE_BACKEND`` are set to ``postgres``.

Revision ID: 0002_task_report_persistence
Revises: 0001_initial_infrastructure
Create Date: 2026-12-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_task_report_persistence"
down_revision: str | None = "0001_initial_infrastructure"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tasks",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "seq", sa.BigInteger(), sa.Identity(always=False), nullable=False,
        ),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=64), nullable=False),
        sa.Column(
            "route", sa.String(length=64), nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "answer", sa.Text(), nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_tasks")),
        sa.UniqueConstraint("seq", name=op.f("uq_tasks_seq")),
    )

    op.create_table(
        "reports",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "seq", sa.BigInteger(), sa.Identity(always=False), nullable=False,
        ),
        sa.Column("title", sa.String(length=80), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "format", sa.String(length=16), nullable=False,
            server_default=sa.text("'markdown'"),
        ),
        sa.Column(
            "markdown", sa.Text(), nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column(
            "content_chars", sa.Integer(), nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "evidence_count", sa.Integer(), nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "supported_claims", sa.Integer(), nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "unsupported_claims", sa.Integer(), nullable=False,
            server_default=sa.text("0"),
        ),
        sa.Column(
            "conflicts", sa.Integer(), nullable=False,
            server_default=sa.text("0"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_reports")),
        sa.UniqueConstraint("seq", name=op.f("uq_reports_seq")),
    )
    op.create_index(
        op.f("ix_reports_request_id"),
        "reports",
        ["request_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_reports_request_id"), table_name="reports")
    op.drop_table("reports")
    op.drop_table("tasks")
