"""Report object storage metadata (Phase 1.7).

Adds ``reports.object_key`` so a report body uploaded to MinIO can be located
after a restart.  The Markdown body stays in ``reports.markdown`` as the
fallback when object storage is disabled or temporarily unavailable.

Revision ID: 0005_report_object_storage
Revises: 0004_auth_rbac_foundation
Create Date: 2026-12-08
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0005_report_object_storage"
down_revision: str | None = "0004_auth_rbac_foundation"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "reports",
        sa.Column("object_key", sa.String(length=512), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("reports", "object_key")
