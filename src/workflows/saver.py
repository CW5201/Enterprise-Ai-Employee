"""LangGraph checkpointer factory (Phase 4.2).

The workflow runner pauses with ``interrupt()`` and resumes with
``Command(resume=...)``; both require a LangGraph checkpointer.

- default ``memory``: one process-wide :class:`MemorySaver` — resumable within
  the current process, no new infrastructure;
- ``postgres``: a real :class:`AsyncPostgresSaver` opened per operation, so a
  ``waiting_approval`` run survives a restart.  The checkpointer tables are
  managed by LangGraph's own ``setup()`` (idempotent), not by our Alembic
  chain, so ``alembic check`` stays clean.

Nothing connects at import time.  If ``postgres`` is requested but the database
is not configured, the factory falls back to the in-memory saver and logs a
warning (the same fail-soft rule used by the approval queue).
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from langgraph.checkpoint.memory import MemorySaver

from src.core.config_loader import WorkflowSettings, get_settings
from src.db.config import build_libpq_dsn

logger = logging.getLogger("eae.workflows.saver")

__all__ = ["CheckpointerFactory"]


class CheckpointerFactory:
    """Yield a checkpointer for one graph invocation."""

    def __init__(self, settings: WorkflowSettings) -> None:
        self._settings = settings
        self._memory: MemorySaver | None = None

    @property
    def memory(self) -> MemorySaver:
        if self._memory is None:
            self._memory = MemorySaver()
        return self._memory

    @property
    def use_postgres(self) -> bool:
        return (
            self._settings.checkpointer == "postgres"
            and get_settings().database.configured
        )

    @asynccontextmanager
    async def open(self) -> AsyncIterator[Any]:
        if self.use_postgres:
            # Imported lazily so a deployment without the Postgres extra still
            # runs the memory checkpointer path.
            from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

            dsn = build_libpq_dsn(get_settings().database)
            async with AsyncPostgresSaver.from_conn_string(dsn) as saver:
                await saver.setup()
                yield saver
            return
        if self._settings.checkpointer == "postgres":
            logger.warning(
                "workflows.checkpointer=postgres but PostgreSQL is not "
                "configured; using the in-memory checkpointer",
            )
        elif self._settings.checkpointer != "memory":
            logger.warning(
                "unknown workflows.checkpointer=%r; using memory (valid: "
                "memory, postgres)",
                self._settings.checkpointer,
            )
        yield self.memory

    def reset(self) -> None:
        self._memory = None
