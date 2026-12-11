"""Alembic environment for the Phase 1.1 PostgreSQL infrastructure.

The DSN is built from the same settings loader the application uses
(``config/settings.yaml`` -> ``POSTGRES_*`` / ``DATABASE_URL``).  A password is
never written to ``alembic.ini`` or logged here.

Offline mode (``alembic upgrade --sql``) and online mode are both supported.
Tests may inject an existing SQLAlchemy connection through
``config.attributes["connection"]``.
"""

from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

# Import every mapped model so ``Base.metadata`` is complete for autogenerate
# and ``alembic check``.
from src.db import models  # noqa: F401  (side effect: register tables)
from src.db.base import Base
from src.db.config import build_database_url, connect_args, get_database_settings

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata

# Phase 4.2: LangGraph's ``AsyncPostgresSaver.setup()`` owns its own tables.
# They live in the same database but are deliberately outside this migration
# chain, so autogenerate / ``alembic check`` must ignore them.
_EXTERNAL_TABLES = {
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
    "checkpoint_migrations",
}


def _include_name(name, type_, parent_names) -> bool:  # noqa: ANN001
    if type_ == "table" and name in _EXTERNAL_TABLES:
        return False
    if type_ in ("index", "unique_constraint", "foreign_key_constraint"):
        parent = (parent_names or {}).get("table_name")
        if parent in _EXTERNAL_TABLES:
            return False
    return True


def _run_migrations(connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_name=_include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_offline() -> None:
    settings = get_database_settings()
    url = build_database_url(settings).render_as_string(hide_password=False)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        include_name=_include_name,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _run_migrations(connection)
        return

    settings = get_database_settings()
    engine = create_engine(
        build_database_url(settings),
        poolclass=pool.NullPool,
        connect_args=connect_args(settings),
    )
    try:
        with engine.connect() as new_connection:
            _run_migrations(new_connection)
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
