"""API routes: MCP Tool Center (Phase 2.1).

Read-only discovery plus one governed invocation endpoint.  The center itself
is disabled by default; when disabled, list endpoints return empty arrays and
``POST /api/mcp/call`` returns ``503``.

Permission mapping reuses the existing codes so the RBAC seed set stays
unchanged: reads require ``tasks:read`` (or ``audit:read`` for the call audit
log), invocations require ``tasks:write``; per-tool permissions configured on
the server are enforced inside :class:`MCPToolCenter`.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from src.auth.dependencies import CurrentUser, require_permission
from src.core.config_loader import MCPSettings, get_settings
from src.mcp import (
    MCPCircuitOpenError,
    MCPDisabledError,
    MCPPermissionError,
    MCPServerNotFoundError,
    MCPToolCenter,
    MCPToolNotFoundError,
)

logger = logging.getLogger("eae.api.mcp")

router = APIRouter(tags=["mcp"])

_center: MCPToolCenter | None = None
_center_settings: MCPSettings | None = None


def get_tool_center() -> MCPToolCenter:
    """Return a process-wide center, rebuilt when the configuration changes."""
    global _center, _center_settings
    settings = get_settings().mcp
    if _center is None or _center_settings != settings:
        _center = MCPToolCenter(settings)
        _center_settings = settings
    return _center


def reset_tool_center() -> None:
    """Drop the cached center (tests / configuration reload)."""
    global _center, _center_settings
    _center = None
    _center_settings = None


class MCPServerOut(BaseModel):
    name: str
    transport: str
    enabled: bool
    reachable: bool
    tool_count: int = 0
    error: str | None = None


class MCPToolOut(BaseModel):
    server: str
    name: str
    qualified_name: str
    description: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    risk_level: str = "low"
    permissions: list[str] = Field(default_factory=list)


class MCPCallRequest(BaseModel):
    server: str
    tool: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class MCPCallResponse(BaseModel):
    server: str
    tool: str
    ok: bool
    data: Any = None
    error: str | None = None
    duration_ms: float = 0.0
    attempts: int = 1
    risk_level: str = "low"


class MCPAuditOut(BaseModel):
    ts: float
    server: str
    tool: str
    ok: bool
    error: str | None = None
    duration_ms: float = 0.0
    attempts: int = 1
    risk_level: str = "low"
    circuit_open: bool = False
    user: str | None = None
    input: Any = None


@router.get(
    "/mcp/servers",
    response_model=list[MCPServerOut],
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_mcp_servers(
    refresh: bool = Query(default=False),
    user: CurrentUser = None,
) -> list[MCPServerOut]:
    """Configured servers with health and discovered tool count."""
    center = get_tool_center()
    return [
        MCPServerOut(
            name=item.name,
            transport=item.transport,
            enabled=item.enabled,
            reachable=item.reachable,
            tool_count=item.tool_count,
            error=item.error,
        )
        for item in center.servers(refresh=refresh)
    ]


@router.get(
    "/mcp/tools",
    response_model=list[MCPToolOut],
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_mcp_tools(
    refresh: bool = Query(default=False),
    user: CurrentUser = None,
) -> list[MCPToolOut]:
    """Flattened tool catalog with schema, risk and required permissions."""
    center = get_tool_center()
    return [
        MCPToolOut(
            server=item.server,
            name=item.name,
            qualified_name=item.qualified_name,
            description=item.description,
            input_schema=item.schema,
            risk_level=item.risk_level,
            permissions=list(item.permissions),
        )
        for item in center.tools(refresh=refresh)
    ]


@router.post(
    "/mcp/call",
    response_model=MCPCallResponse,
    dependencies=[Depends(require_permission("tasks:write"))],
)
def call_mcp_tool(
    body: MCPCallRequest,
    user: CurrentUser = None,
) -> MCPCallResponse:
    """Invoke one MCP tool under permission, risk, retry and circuit policy."""
    center = get_tool_center()
    try:
        result = center.call(
            body.server, body.tool, body.arguments, user=user,
        )
    except MCPDisabledError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=exc.message,
        ) from exc
    except (MCPServerNotFoundError, MCPToolNotFoundError) as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail=exc.message,
        ) from exc
    except MCPPermissionError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN, detail=exc.message,
        ) from exc
    except MCPCircuitOpenError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=exc.message,
        ) from exc

    return MCPCallResponse(
        server=result.server,
        tool=result.tool,
        ok=result.ok,
        data=result.data,
        error=result.error,
        duration_ms=result.duration_ms,
        attempts=result.attempts,
        risk_level=result.risk_level,
    )


@router.get(
    "/mcp/audit",
    response_model=list[MCPAuditOut],
    dependencies=[Depends(require_permission("audit:read"))],
)
def list_mcp_audit(
    limit: int = Query(default=100, ge=1, le=1000),
    user: CurrentUser = None,
) -> list[MCPAuditOut]:
    """Recent MCP invocations (newest first), arguments redacted."""
    center = get_tool_center()
    records = list(reversed(center.audit_log))[:limit]
    return [MCPAuditOut(**record) for record in records]


__all__ = [
    "MCPAuditOut",
    "MCPCallRequest",
    "MCPCallResponse",
    "MCPServerOut",
    "MCPToolOut",
    "get_tool_center",
    "reset_tool_center",
    "router",
]
