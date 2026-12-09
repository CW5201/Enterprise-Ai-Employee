"""MCP-specific errors (Phase 2.1).

Kept separate from :mod:`src.core.exceptions` so the tool center can carry
HTTP-mappable error codes without growing the core exception catalogue.
"""

from __future__ import annotations

from typing import Any

from src.core.exceptions import AppError

__all__ = [
    "MCPBackendError",
    "MCPCircuitOpenError",
    "MCPDisabledError",
    "MCPError",
    "MCPPermissionError",
    "MCPServerNotFoundError",
    "MCPToolNotFoundError",
]


class MCPError(AppError):
    """Base class for MCP tool-center failures."""

    code = "mcp_error"


class MCPDisabledError(MCPError):
    """The tool center is disabled by configuration."""

    code = "mcp_disabled"


class MCPServerNotFoundError(MCPError):
    """The requested MCP server is unknown or disabled."""

    code = "mcp_server_not_found"


class MCPToolNotFoundError(MCPError):
    """The requested tool is not advertised by its server."""

    code = "mcp_tool_not_found"


class MCPPermissionError(MCPError):
    """The caller may not invoke this tool (permission or risk policy)."""

    code = "mcp_permission_denied"


class MCPCircuitOpenError(MCPError):
    """The server's circuit breaker is open; calls are temporarily blocked."""

    code = "mcp_circuit_open"


class MCPBackendError(MCPError):
    """The transport / SDK could not complete the request."""

    code = "mcp_backend_error"

    def __init__(
        self, message: str, *, details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, details=details)
