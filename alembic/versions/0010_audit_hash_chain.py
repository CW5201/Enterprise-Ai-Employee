"""Audit ledger hash chain (Phase 6.4).

Adds two nullable columns to ``audit_logs``:

- ``prev_hash``   the previous row's ``record_hash`` (genesis for the first row);
- ``record_hash`` SHA-256 over the persisted record, chained to ``prev_hash``.

Nullable on purpose: rows written before this revision are *legacy* and stay
unhashed, so the upgrade never rewrites history.  New rows are always hashed by
:class:`src.db.repositories.audit_repository.PostgresAuditRepository`.

Revision ID: 0010_audit_hash_chain
Revises: 0009_trace_records
Create Date: 2026-12-13
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0010_audit_hash_chain"
down_revision: str | None = "0009_trace_records"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "audit_logs", sa.Column("prev_hash", sa.String(length=64), nullable=True),
    )
    op.add_column(
        "audit_logs",
        sa.Column("record_hash", sa.String(length=64), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("audit_logs", "record_hash")
    op.drop_column("audit_logs", "prev_hash")
