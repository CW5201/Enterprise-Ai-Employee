"""Declarative base for every PostgreSQL model (Phase 1.1).

A single :class:`Base` and a deterministic constraint naming convention are
the foundation for Alembic: generated migration names stay stable, so
``alembic check`` can compare metadata and schema without noise.

Phase 1.1 intentionally defines **no business tables**.  The only mapped model
is :class:`src.db.models.SystemMetadata`, a technical key/value table used to
verify migrations and transactions.  Task / Report models arrive in later
phases.
"""

from __future__ import annotations

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# Alembic-friendly naming convention: every constraint gets a stable name even
# when it is created from an unnamed ``PrimaryKeyConstraint`` / index.
NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    """Shared SQLAlchemy 2.0 declarative base."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)


__all__ = ["Base", "NAMING_CONVENTION"]
