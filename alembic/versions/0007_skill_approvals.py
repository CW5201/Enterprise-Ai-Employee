"""Persistent skill approval queue (Phase 4.1).

Creates ``skill_approvals``: one row per ``(run_id, step_id)`` high-risk skill
step.  The approval gate writes a ``pending`` row before any high-risk
capability runs; approving the row lets a resumed run execute that step, and
rejecting / expiring keeps it blocked.

Enabled per deployment with ``SKILLS_APPROVAL_STORE=postgres`` (the default is
the in-memory queue, which behaves exactly like the Phase 3 blocker but can be
approved/rejected at runtime).

Revision ID: 0007_skill_approvals
Revises: 0006_department_isolation
Create Date: 2026-12-10
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0007_skill_approvals"
down_revision: str | None = "0006_department_isolation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "skill_approvals",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column(
            "seq", sa.BigInteger(), sa.Identity(always=False), nullable=False,
        ),
        sa.Column("department_id", sa.String(length=36), nullable=True),
        sa.Column("run_id", sa.String(length=128), nullable=False),
        sa.Column("skill", sa.String(length=128), nullable=False),
        sa.Column(
            "version", sa.String(length=32), nullable=False,
            server_default=sa.text("''"),
        ),
        sa.Column("step_id", sa.String(length=128), nullable=False),
        sa.Column("capability", sa.String(length=64), nullable=False),
        sa.Column(
            "risk_level", sa.String(length=16), nullable=False,
            server_default=sa.text("'high'"),
        ),
        sa.Column(
            "status", sa.String(length=16), nullable=False,
            server_default=sa.text("'pending'"),
        ),
        sa.Column("requested_by", sa.String(length=128), nullable=True),
        sa.Column(
            "reason", sa.Text(), nullable=False, server_default=sa.text("''"),
        ),
        sa.Column(
            "payload", sa.Text(), nullable=False, server_default=sa.text("'{}'"),
        ),
        sa.Column("decided_by", sa.String(length=128), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "comment", sa.Text(), nullable=False, server_default=sa.text("''"),
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["department_id"],
            ["departments.id"],
            name=op.f("fk_skill_approvals_department_id_departments"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_skill_approvals")),
        sa.UniqueConstraint("seq", name=op.f("uq_skill_approvals_seq")),
        sa.UniqueConstraint(
            "run_id", "step_id", name="uq_skill_approvals_run_step",
        ),
    )
    op.create_index(
        op.f("ix_skill_approvals_department_id"),
        "skill_approvals",
        ["department_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_skill_approvals_run_id"),
        "skill_approvals",
        ["run_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_skill_approvals_status"),
        "skill_approvals",
        ["status"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_skill_approvals_status"), table_name="skill_approvals",
    )
    op.drop_index(
        op.f("ix_skill_approvals_run_id"), table_name="skill_approvals",
    )
    op.drop_index(
        op.f("ix_skill_approvals_department_id"), table_name="skill_approvals",
    )
    op.drop_table("skill_approvals")
