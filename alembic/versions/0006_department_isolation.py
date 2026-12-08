"""Department data isolation for Task / Report / Audit (Phase 1.8).

Adds a nullable ``department_id`` to the three business tables and indexes it
so list queries can filter cheaply.  Existing rows keep ``NULL`` — they are
visible to anonymous / legacy callers and to administrators, but not to a
department-scoped user.

Revision ID: 0006_department_isolation
Revises: 0005_report_object_storage
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_department_isolation"
down_revision: str | None = "0005_report_object_storage"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_TABLES = ("tasks", "reports", "audit_logs")


def upgrade() -> None:
    for table in _TABLES:
        op.add_column(
            table,
            sa.Column(
                "department_id",
                sa.String(length=36),
                sa.ForeignKey("departments.id", ondelete="SET NULL"),
                nullable=True,
            ),
        )
        op.create_index(
            f"ix_{table}_department_id", table, ["department_id"], unique=False,
        )


def downgrade() -> None:
    for table in reversed(_TABLES):
        op.drop_index(f"ix_{table}_department_id", table_name=table)
        op.drop_column(table, "department_id")
