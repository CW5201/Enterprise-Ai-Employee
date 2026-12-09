"""Typed results for the MCP tool center (Phase 2.1)."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

__all__ = [
    "MCPCallResult",
    "MCPServerStatus",
    "MCPToolDefinition",
]


@dataclass(frozen=True)
class MCPToolDefinition:
    """One tool advertised by an MCP server, enriched with governance metadata."""

    server: str
    name: str
    description: str = ""
    input_schema: dict[str, Any] = field(default_factory=dict)
    risk_level: str = "low"
    permissions: tuple[str, ...] = ()

    @property
    def qualified_name(self) -> str:
        return f"{self.server}.{self.name}"

    @property
    def schema(self) -> dict[str, Any]:
        """JSON-schema-like description of the arguments (SDK ``inputSchema``)."""
        return self.input_schema or {}


@dataclass(frozen=True)
class MCPServerStatus:
    """Health / discovery snapshot for one configured server."""

    name: str
    transport: str
    enabled: bool
    reachable: bool
    tool_count: int = 0
    error: str | None = None


@dataclass
class MCPCallResult:
    """Uniform envelope for one tool invocation."""

    server: str
    tool: str
    ok: bool
    data: Any = None
    error: str | None = None
    duration_ms: float = 0.0
    attempts: int = 1
    risk_level: str = "low"
    circuit_open: bool = False

    def to_audit_record(self) -> dict[str, Any]:
        return {
            "server": self.server,
            "tool": self.tool,
            "ok": self.ok,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "attempts": self.attempts,
            "risk_level": self.risk_level,
            "circuit_open": self.circuit_open,
        }
