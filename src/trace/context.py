"""Task trace context (Phase 5.2).

A trace is bound to the current request / graph run through ``contextvars`` so
model usage sinks, tool-call hooks and the task runner do not need to thread a
``request_id`` through every node:

- the blocking chat route binds the context before ``DigitalEmployee.run``;
- the SSE route binds it in the async request body, which Starlette copies for
  every generator step (the same trick used for the latency table);
- the usage sink reads it when a model call completes.

An empty context is valid: records then use whatever ``request_id`` / task the
caller passes explicitly, and ``department_id`` stays ``None``.
"""

from __future__ import annotations

import contextlib
import contextvars
from collections.abc import Iterator
from dataclasses import dataclass, replace

__all__ = [
    "TraceContext",
    "get_trace_context",
    "get_trace_node",
    "node_scope",
    "reset_trace_context",
    "reset_trace_node",
    "set_trace_context",
    "set_trace_node",
    "trace_scope",
]


@dataclass(frozen=True)
class TraceContext:
    """Identifiers shared by every trace record produced for one task."""

    request_id: str | None = None
    task: str | None = None
    department_id: str | None = None


_CONTEXT: contextvars.ContextVar[TraceContext | None] = contextvars.ContextVar(
    "eae_trace_context", default=None,
)
_NODE: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "eae_trace_node", default=None,
)


def get_trace_context() -> TraceContext:
    return _CONTEXT.get() or TraceContext()


def get_trace_node() -> str | None:
    """The stage / graph node currently executing (``None`` outside one)."""
    return _NODE.get()


def set_trace_node(node: str | None) -> contextvars.Token[str | None]:
    return _NODE.set(node)


def reset_trace_node(token: contextvars.Token[str | None]) -> None:
    _NODE.reset(token)


@contextlib.contextmanager
def node_scope(node: str) -> Iterator[str]:
    """Bind the current node name for model / tool attribution.

    The previous value is restored with :func:`set_trace_node` rather than a
    ``Token.reset``: Starlette's SSE body is driven by
    ``iterate_in_threadpool()``, which copies the task context for every
    ``__next__()``.  A token created in one step therefore cannot be reset in
    the next one (``ValueError: ... created in a different Context``), while a
    plain re-set is safe in both cases.
    """
    previous = get_trace_node()
    set_trace_node(node)
    try:
        yield node
    finally:
        set_trace_node(previous)


def set_trace_context(
    *,
    request_id: str | None = None,
    task: str | None = None,
    department_id: str | None = None,
) -> contextvars.Token[TraceContext | None]:
    """Replace the current context; ``None`` keeps the existing value."""
    current = get_trace_context()
    updated = replace(
        current,
        request_id=request_id if request_id is not None else current.request_id,
        task=task if task is not None else current.task,
        department_id=(
            department_id if department_id is not None else current.department_id
        ),
    )
    return _CONTEXT.set(updated)


def reset_trace_context(token: contextvars.Token[TraceContext | None]) -> None:
    _CONTEXT.reset(token)


@contextlib.contextmanager
def trace_scope(
    *,
    request_id: str | None = None,
    task: str | None = None,
    department_id: str | None = None,
) -> Iterator[TraceContext]:
    """Context manager wrapper around :func:`set_trace_context`."""
    token = set_trace_context(
        request_id=request_id, task=task, department_id=department_id,
    )
    try:
        yield get_trace_context()
    finally:
        reset_trace_context(token)
