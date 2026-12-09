"""Shared helpers for the optional MCP adapters (Phase 2.3).

Adapters that talk to an external system must never pretend success when the
deployment has not configured them.  ``unavailable`` returns a structured,
non-throwing result so the tool call stays observable (``ok=true``) while the
payload clearly says the capability is off and no action was taken.
"""

from __future__ import annotations

from typing import Any

__all__ = ["available", "unavailable"]


def unavailable(component: str, reason: str) -> dict[str, Any]:
    """Structured "not configured" response (never a fake success)."""
    return {
        "component": component,
        "available": False,
        "status": "unavailable",
        "reason": reason,
    }


def available(component: str, **extra: Any) -> dict[str, Any]:
    """Structured "configured" response for status tools."""
    payload: dict[str, Any] = {
        "component": component,
        "available": True,
        "status": "available",
    }
    payload.update(extra)
    return payload
