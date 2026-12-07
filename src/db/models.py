"""Technical PostgreSQL models (Phase 1.1).

Only infrastructure metadata lives here.  Task, Report, Audit and RBAC tables
are explicitly out of scope for Phase 1.1.

``SystemMetadata`` is a real table (created by the Alembic baseline) that lets
the infrastructure tests prove DDL, commit and rollback behaviour on a real
PostgreSQL database without introducing business data.
"""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, String, Text, func, text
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


__all__ = ["SystemMetadata"]
