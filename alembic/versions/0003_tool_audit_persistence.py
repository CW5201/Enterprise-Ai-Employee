"""Tool-call audit persistence (Phase 1.4).

Creates ``audit_logs``, the persistent ledger for the tool calls every run
produces.  Enabled per deployment with ``AUDIT_STORE_BACKEND=postgres``.

Revision ID: 0003_tool_audit_persistence
Revises: 0002_task_report_persistence
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_tool_audit_persistence"
down_revision: str | None = "0002_task_report_persistence"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "audit_logs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "seq", sa.BigInteger(), sa.Identity(always=False), nullable=False,
        ),
        sa.Column("request_id", sa.String(length=128), nullable=False),
        sa.Column(
            "question", sa.Text(), nullable=False, server_default=sa.text("''"),
        ),
        sa.Column("tool", sa.String(length=64), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("evidence_ref", sa.String(length=256), nullable=True),
        sa.Column("duration_ms", sa.Float(), nullable=True),
        sa.Column("audit_id", sa.String(length=128), nullable=True),
        sa.Column(
            "input", sa.Text(), nullable=False, server_default=sa.text("'{}'"),
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_logs")),
        sa.UniqueConstraint("seq", name=op.f("uq_audit_logs_seq")),
    )
    op.create_index(
        op.f("ix_audit_logs_request_id"),
        "audit_logs",
        ["request_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_audit_logs_request_id"), table_name="audit_logs")
    op.drop_table("audit_logs")
