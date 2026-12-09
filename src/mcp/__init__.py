"""MCP Tool Center foundation (Phase 2.1).

Exposes the registry, transport adapter and result models used by the
``/api/mcp`` routes.  Disabled by default: no server is contacted until a
deployment sets ``MCP_ENABLED=true`` and configures ``mcp.servers``.
"""

from __future__ import annotations

from src.mcp.errors import (
    MCPBackendError,
    MCPCircuitOpenError,
    MCPDisabledError,
    MCPError,
    MCPPermissionError,
    MCPServerNotFoundError,
    MCPToolNotFoundError,
)
from src.mcp.models import MCPCallResult, MCPServerStatus, MCPToolDefinition
from src.mcp.registry import MCPToolCenter

__all__ = [
    "MCPBackendError",
    "MCPCallResult",
    "MCPCircuitOpenError",
    "MCPDisabledError",
    "MCPError",
    "MCPPermissionError",
    "MCPServerNotFoundError",
    "MCPServerStatus",
    "MCPToolCenter",
    "MCPToolDefinition",
    "MCPToolNotFoundError",
]
