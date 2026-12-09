"""MCP Tool Center: discovery, governance, retry, circuit breaker, audit.

The center is deliberately synchronous (the API routes are ``def``) and
depends on :class:`src.mcp.transport.ToolBackend` rather than the SDK, which
keeps it easy to test without spawning subprocesses.

Governance for Phase 2.1:

- every tool inherits its server's ``risk_level`` and required ``permissions``;
- a caller must hold all required permissions unless it is a superuser;
- ``high`` risk tools additionally require the ``admin`` role (a real approval
  queue arrives in Phase 4);
- calls retry up to ``server.max_retries`` times, then open a per-server
  circuit breaker for ``circuit_cooldown_seconds`` after
  ``failure_threshold`` consecutive failures;
- every call is written to an in-memory audit log (arguments redacted).
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from src.core.config_loader import MCPServerSettings, MCPSettings
from src.mcp.errors import (
    MCPCircuitOpenError,
    MCPDisabledError,
    MCPPermissionError,
    MCPServerNotFoundError,
    MCPToolNotFoundError,
)
from src.mcp.models import MCPCallResult, MCPServerStatus, MCPToolDefinition
from src.mcp.transport import SDKToolBackend, ToolBackend

logger = logging.getLogger("eae.mcp.registry")

__all__ = ["MCPToolCenter"]

_SENSITIVE_KEYS = ("password", "secret", "token", "api_key", "apikey", "authorization")


class MCPToolCenter:
    """Configured set of MCP servers plus the governance around them."""

    def __init__(
        self,
        settings: MCPSettings,
        *,
        backend: ToolBackend | None = None,
        clock: Callable[[], float] = time.monotonic,
        audit_sink: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self._settings = settings
        self._backend: ToolBackend = backend or SDKToolBackend()
        self._clock = clock
        self._audit_sink = audit_sink
        self._servers: dict[str, MCPServerSettings] = {
            s.name: s for s in settings.servers if s.name
        }
        self._tools_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}
        self._status_cache: dict[str, tuple[float, MCPServerStatus]] = {}
        self._failures: dict[str, int] = {}
        self._open_until: dict[str, float] = {}
        self.audit_log: list[dict[str, Any]] = []

    # -- configuration ------------------------------------------------------

    @property
    def enabled(self) -> bool:
        return bool(self._settings.enabled)

    def server_names(self) -> list[str]:
        return sorted(self._servers)

    def _require_enabled(self) -> None:
        if not self.enabled:
            raise MCPDisabledError("MCP tool center is disabled")

    # -- discovery ----------------------------------------------------------

    def servers(self, *, refresh: bool = False) -> list[MCPServerStatus]:
        """Health + tool-count snapshot for every configured server."""
        if not self.enabled:
            return []
        statuses: list[MCPServerStatus] = []
        for server in self._servers.values():
            if not server.enabled:
                statuses.append(
                    MCPServerStatus(
                        name=server.name,
                        transport=server.transport,
                        enabled=False,
                        reachable=False,
                        error="disabled",
                    )
                )
                continue
            statuses.append(self._status(server, refresh=refresh))
        return statuses

    def _status(self, server: MCPServerSettings, *, refresh: bool) -> MCPServerStatus:
        now = self._clock()
        cached = self._status_cache.get(server.name)
        ttl = max(0, self._settings.health_cache_seconds)
        if cached is not None and not refresh and now - cached[0] < ttl:
            return cached[1]

        reachable = False
        count = 0
        error: str | None = None
        try:
            tools = self._discover(server, refresh=refresh)
            reachable = True
            count = len(tools)
        except Exception as exc:  # noqa: BLE001 - health must never raise
            error = _safe_text(str(exc))
            logger.warning("MCP server %s health check failed: %s", server.name, exc)

        status = MCPServerStatus(
            name=server.name,
            transport=server.transport,
            enabled=True,
            reachable=reachable,
            tool_count=count,
            error=error,
        )
        self._status_cache[server.name] = (now, status)
        return status

    def tools(self, *, refresh: bool = False) -> list[MCPToolDefinition]:
        """Flattened catalog of every tool from every reachable server."""
        if not self.enabled:
            return []
        catalog: list[MCPToolDefinition] = []
        for server in self._servers.values():
            if not server.enabled:
                continue
            try:
                raw_tools = self._discover(server, refresh=refresh)
            except Exception as exc:  # noqa: BLE001 - one bad server must not 500
                logger.warning(
                    "MCP server %s discovery failed: %s", server.name, exc,
                )
                continue
            for item in raw_tools:
                name = str(item.get("name", "") or "")
                if not name:
                    continue
                catalog.append(self._definition(server, name, item))
        return catalog

    def _definition(
        self,
        server: MCPServerSettings,
        name: str,
        item: dict[str, Any],
    ) -> MCPToolDefinition:
        """Build a tool definition, applying per-tool risk/permission overrides."""
        risk_level = server.risk_level
        permissions = tuple(server.permissions)
        override = server.tool_overrides.get(name) or {}
        if override.get("risk_level"):
            risk_level = str(override["risk_level"])
        if "permissions" in override:
            permissions = tuple(override["permissions"])
        return MCPToolDefinition(
            server=server.name,
            name=name,
            description=str(item.get("description", "") or ""),
            input_schema=dict(item.get("input_schema") or {}),
            risk_level=risk_level,
            permissions=permissions,
        )

    def _discover(
        self, server: MCPServerSettings, *, refresh: bool,
    ) -> list[dict[str, Any]]:
        now = self._clock()
        cached = self._tools_cache.get(server.name)
        ttl = max(0, self._settings.discovery_cache_seconds)
        if cached is not None and not refresh and now - cached[0] < ttl:
            return cached[1]
        tools = self._backend.list_tools(server)
        self._tools_cache[server.name] = (now, tools)
        return tools

    # -- invocation ---------------------------------------------------------

    def call(
        self,
        server_name: str,
        tool_name: str,
        arguments: dict[str, Any] | None = None,
        *,
        user: dict[str, Any] | None = None,
    ) -> MCPCallResult:
        """Invoke one tool under permission / risk / retry / circuit policy."""
        self._require_enabled()
        server = self._servers.get(server_name)
        if server is None or not server.enabled:
            raise MCPServerNotFoundError(
                f"MCP server {server_name!r} is not configured or disabled",
            )

        definition = self._find_tool(server, tool_name)
        if definition is None:
            raise MCPToolNotFoundError(
                f"tool {tool_name!r} is not advertised by server {server_name!r}",
            )

        self._authorize(definition, user)
        self._check_circuit(server)

        arguments = arguments or {}
        attempts = 0
        max_attempts = 1 + max(0, server.max_retries)
        started = time.perf_counter()
        last_error: str | None = None

        while attempts < max_attempts:
            attempts += 1
            try:
                raw = self._backend.call_tool(server, tool_name, arguments)
            except Exception as exc:  # noqa: BLE001 - transport boundary
                last_error = _safe_text(str(exc))
                self._record_failure(server)
                continue

            self._reset_failures(server)
            duration = _elapsed_ms(started)
            is_error = bool(raw.get("is_error"))
            result = MCPCallResult(
                server=server.name,
                tool=tool_name,
                ok=not is_error,
                data=raw,
                error=None if not is_error else _first_error(raw),
                duration_ms=duration,
                attempts=attempts,
                risk_level=definition.risk_level,
            )
            self._audit(result, user, arguments)
            return result

        result = MCPCallResult(
            server=server.name,
            tool=tool_name,
            ok=False,
            error=last_error,
            duration_ms=_elapsed_ms(started),
            attempts=attempts,
            risk_level=definition.risk_level,
        )
        self._audit(result, user, arguments)
        return result

    def _find_tool(
        self, server: MCPServerSettings, tool_name: str,
    ) -> MCPToolDefinition | None:
        try:
            raw_tools = self._discover(server, refresh=False)
        except Exception:  # noqa: BLE001 - let the caller report not-found
            raw_tools = []
        for item in raw_tools:
            if str(item.get("name", "")) == tool_name:
                return self._definition(server, tool_name, item)
        return None

    # -- policy -------------------------------------------------------------

    def _authorize(
        self, definition: MCPToolDefinition, user: dict[str, Any] | None,
    ) -> None:
        if user is None:
            # Anonymous legacy callers are governed by the route auth mode.
            return
        if user.get("is_superuser"):
            return

        required = set(definition.permissions)
        present = set(user.get("permissions") or [])
        missing = sorted(required - present)
        if missing:
            raise MCPPermissionError(
                f"missing permission for {definition.qualified_name}: "
                + ", ".join(missing),
                details={"missing": missing},
            )

        if definition.risk_level == "high" and "admin" not in (
            user.get("roles") or []
        ):
            raise MCPPermissionError(
                f"high-risk tool {definition.qualified_name} requires an admin "
                "(approval workflow is not implemented yet)",
                details={"risk_level": definition.risk_level},
            )

    def _check_circuit(self, server: MCPServerSettings) -> None:
        open_until = self._open_until.get(server.name)
        if open_until is not None and self._clock() < open_until:
            raise MCPCircuitOpenError(
                f"circuit open for MCP server {server.name!r}; retry later",
                details={"server": server.name},
            )

    def _record_failure(self, server: MCPServerSettings) -> None:
        failures = self._failures.get(server.name, 0) + 1
        self._failures[server.name] = failures
        if failures >= max(1, self._settings.failure_threshold):
            cooldown = max(1, self._settings.circuit_cooldown_seconds)
            self._open_until[server.name] = self._clock() + cooldown
            logger.warning(
                "MCP server %s circuit opened after %s failures",
                server.name, failures,
            )

    def _reset_failures(self, server: MCPServerSettings) -> None:
        self._failures.pop(server.name, None)
        self._open_until.pop(server.name, None)

    # -- audit --------------------------------------------------------------

    def _audit(
        self,
        result: MCPCallResult,
        user: dict[str, Any] | None,
        arguments: dict[str, Any],
    ) -> None:
        record = {
            "ts": time.time(),
            **result.to_audit_record(),
            "user": (user or {}).get("username"),
            "input": _redact(arguments),
        }
        self.audit_log.append(record)
        if len(self.audit_log) > 1000:
            del self.audit_log[: len(self.audit_log) - 1000]
        if self._audit_sink is not None:
            try:
                self._audit_sink(record)
            except Exception:  # noqa: BLE001 - audit sink must not break calls
                logger.warning("MCP audit sink failed", exc_info=True)


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000.0, 2)


def _first_error(raw: dict[str, Any]) -> str:
    content = raw.get("content") or []
    if content:
        return str(content[0])
    return "tool reported an error"


def _redact(value: Any) -> Any:
    if isinstance(value, dict):
        return {
            key: ("***" if _is_sensitive(key) else _redact(item))
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_redact(item) for item in value]
    return value


def _is_sensitive(key: str) -> bool:
    lowered = key.lower()
    return any(marker in lowered for marker in _SENSITIVE_KEYS)


def _safe_text(text: str, limit: int = 300) -> str:
    return text.replace("\n", " ")[:limit]
