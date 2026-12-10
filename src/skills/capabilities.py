"""Capability registry: the bridge between skills and concrete tools.

A skill never imports SQL / MCP / email code directly; it names a capability.
Deployments (or tests) register a provider under that name.  This keeps the
skill contract stable while the underlying implementation can be an internal
tool, an MCP adapter, or a fake in a unit test.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, Protocol, runtime_checkable

from src.skills.models import CapabilityResult

__all__ = [
    "CallableCapabilityProvider",
    "CapabilityProvider",
    "CapabilityRegistry",
    "ToolCapabilityProvider",
]


@runtime_checkable
class CapabilityProvider(Protocol):
    """One executable capability."""

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult: ...


class CapabilityRegistry:
    """Name -> provider mapping with explicit replacement semantics."""

    def __init__(self) -> None:
        self._providers: dict[str, CapabilityProvider] = {}

    def register(
        self,
        name: str,
        provider: CapabilityProvider,
        *,
        replace: bool = False,
    ) -> None:
        key = (name or "").strip()
        if not key:
            raise ValueError("capability name must be non-empty")
        if key in self._providers and not replace:
            raise ValueError(f"capability already registered: {key}")
        self._providers[key] = provider

    def unregister(self, name: str) -> bool:
        return self._providers.pop(name, None) is not None

    def get(self, name: str) -> CapabilityProvider | None:
        return self._providers.get(name)

    def require(self, name: str) -> CapabilityProvider:
        provider = self.get(name)
        if provider is None:
            raise KeyError(name)
        return provider

    def has(self, name: str) -> bool:
        return name in self._providers

    def names(self) -> list[str]:
        return sorted(self._providers)

    def __len__(self) -> int:
        return len(self._providers)


class CallableCapabilityProvider:
    """Adapt a plain function to the capability protocol.

    ``with_user=True`` passes the caller as a ``user=`` keyword argument; the
    default calls ``func(**arguments)`` so simple internal tools stay simple.
    """

    def __init__(
        self,
        func: Callable[..., Any],
        *,
        with_user: bool = False,
    ) -> None:
        self._func = func
        self._with_user = with_user

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        raw = (
            self._func(**arguments, user=user)
            if self._with_user
            else self._func(**arguments)
        )
        return normalize_result(raw)


class ToolCapabilityProvider:
    """Adapt an internal :class:`src.tools.base.ToolRegistry` tool."""

    def __init__(self, registry: Any, tool_name: str) -> None:
        self._registry = registry
        self._tool_name = tool_name

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        result = self._registry.call(self._tool_name, **arguments)
        return CapabilityResult(
            ok=bool(result.ok),
            data=result.data,
            error=result.error,
            metadata={
                **dict(getattr(result, "metadata", {}) or {}),
                "evidence_ref": getattr(result, "evidence_ref", None),
            },
        )


def normalize_result(raw: Any) -> CapabilityResult:
    """Coerce a provider return value into :class:`CapabilityResult`."""
    if isinstance(raw, CapabilityResult):
        return raw
    return CapabilityResult(ok=True, data=raw)
