"""Phase 2.1 MCP Tool Center unit tests (fake transport)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from src.core.config_loader import MCPServerSettings, MCPSettings
from src.mcp.errors import (
    MCPCircuitOpenError,
    MCPDisabledError,
    MCPPermissionError,
    MCPToolNotFoundError,
)
from src.mcp.registry import MCPToolCenter

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


class FakeBackend:
    """In-memory transport used by the registry tests."""

    def __init__(self) -> None:
        self.tools: dict[str, list[dict[str, Any]]] = {
            "srv": [
                {
                    "name": "echo",
                    "description": "Echo text back",
                    "input_schema": {"text": "string"},
                }
            ]
        }
        self.list_calls = 0
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.fail_calls = 0
        self.list_failures = 0
        self.raise_on_list = False

    def list_tools(self, server: MCPServerSettings) -> list[dict[str, Any]]:
        self.list_calls += 1
        if self.raise_on_list or self.list_failures > 0:
            self.list_failures = max(0, self.list_failures - 1)
            raise RuntimeError("discovery unavailable")
        return list(self.tools.get(server.name, []))

    def call_tool(
        self,
        server: MCPServerSettings,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        if self.fail_calls > 0:
            self.fail_calls -= 1
            raise RuntimeError("transport boom")
        self.calls.append((server.name, name, arguments))
        return {
            "is_error": False,
            "content": [f"echo:{arguments.get('text', '')}"],
            "structured": None,
            "meta": None,
        }

    def ping(self, server: MCPServerSettings) -> bool:
        return True


def _server(**overrides: Any) -> MCPServerSettings:
    defaults: dict[str, Any] = {
        "name": "srv",
        "transport": "stdio",
        "command": "python",
        "timeout_seconds": 5,
        "risk_level": "low",
        "permissions": [],
    }
    defaults.update(overrides)
    return MCPServerSettings(**defaults)


def _settings(**overrides: Any) -> MCPSettings:
    defaults: dict[str, Any] = {
        "enabled": True,
        "health_cache_seconds": 30,
        "discovery_cache_seconds": 60,
        "failure_threshold": 3,
        "circuit_cooldown_seconds": 30,
        "servers": [_server()],
    }
    defaults.update(overrides)
    return MCPSettings(**defaults)


def _user(
    *,
    permissions: tuple[str, ...] = (),
    roles: tuple[str, ...] = ("employee",),
    is_superuser: bool = False,
) -> dict[str, Any]:
    return {
        "username": "tester",
        "roles": list(roles),
        "permissions": list(permissions),
        "is_superuser": is_superuser,
    }


class TestSettingsParsing:
    def test_from_dict_normalises_transport_and_risk(self) -> None:
        settings = MCPSettings.from_dict(
            {
                "enabled": "true",
                "servers": [
                    {
                        "name": "http-one",
                        "transport": "streamable_http",
                        "url": "http://127.0.0.1:8000/mcp",
                        "risk_level": "HIGH",
                        "permissions": ["tasks:write"],
                    },
                    {"name": "", "transport": "stdio"},
                ],
            }
        )
        assert settings.enabled is True
        assert len(settings.servers) == 1
        server = settings.servers[0]
        assert server.transport == "http"
        assert server.risk_level == "high"
        assert server.permissions == ["tasks:write"]
        assert settings.configured is True

    def test_defaults_are_disabled(self) -> None:
        settings = MCPSettings.from_dict({})
        assert settings.enabled is False
        assert settings.servers == []
        assert settings.configured is False


class TestDiscovery:
    def test_disabled_center_is_inert(self) -> None:
        center = MCPToolCenter(_settings(enabled=False), backend=FakeBackend())
        assert center.servers() == []
        assert center.tools() == []
        with pytest.raises(MCPDisabledError):
            center.call("srv", "echo", {})

    def test_tools_carry_schema_risk_and_permissions(self) -> None:
        backend = FakeBackend()
        center = MCPToolCenter(
            _settings(servers=[_server(risk_level="medium", permissions=["tasks:read"])]),
            backend=backend,
        )
        tools = center.tools()
        assert [tool.qualified_name for tool in tools] == ["srv.echo"]
        assert tools[0].description == "Echo text back"
        assert tools[0].schema == {"text": "string"}
        assert tools[0].risk_level == "medium"
        assert tools[0].permissions == ("tasks:read",)

    def test_discovery_is_cached_and_refreshable(self) -> None:
        backend = FakeBackend()
        center = MCPToolCenter(_settings(), backend=backend)
        center.tools()
        center.tools()
        assert backend.list_calls == 1
        center.tools(refresh=True)
        assert backend.list_calls == 2

    def test_server_health_reports_tool_count(self) -> None:
        center = MCPToolCenter(_settings(), backend=FakeBackend())
        statuses = center.servers(refresh=True)
        assert statuses[0].name == "srv"
        assert statuses[0].reachable is True
        assert statuses[0].tool_count == 1

    def test_unreachable_server_does_not_raise(self) -> None:
        backend = FakeBackend()
        backend.raise_on_list = True
        center = MCPToolCenter(_settings(), backend=backend)
        assert center.tools() == []
        statuses = center.servers(refresh=True)
        assert statuses[0].reachable is False
        assert "discovery unavailable" in (statuses[0].error or "")

    def test_disabled_server_is_listed_but_not_discovered(self) -> None:
        backend = FakeBackend()
        center = MCPToolCenter(
            _settings(servers=[_server(enabled=False)]), backend=backend,
        )
        assert center.tools() == []
        assert center.servers()[0].enabled is False
        assert backend.list_calls == 0


class TestInvocation:
    def test_call_success_and_audit(self) -> None:
        backend = FakeBackend()
        center = MCPToolCenter(_settings(), backend=backend)
        result = center.call(
            "srv", "echo", {"text": "hi", "password": "secret"},
            user=_user(),
        )
        assert result.ok is True
        assert result.data["content"] == ["echo:hi"]
        assert result.attempts == 1
        assert backend.calls == [("srv", "echo", {"text": "hi", "password": "secret"})]
        audit = center.audit_log[-1]
        assert audit["server"] == "srv"
        assert audit["input"]["password"] == "***"
        assert audit["user"] == "tester"

    def test_unknown_tool(self) -> None:
        center = MCPToolCenter(_settings(), backend=FakeBackend())
        with pytest.raises(MCPToolNotFoundError):
            center.call("srv", "missing", {})

    def test_missing_permission_is_denied(self) -> None:
        center = MCPToolCenter(
            _settings(servers=[_server(permissions=["mcp:secret"])]),
            backend=FakeBackend(),
        )
        with pytest.raises(MCPPermissionError):
            center.call("srv", "echo", {}, user=_user())

    def test_superuser_bypasses_permissions(self) -> None:
        center = MCPToolCenter(
            _settings(servers=[_server(permissions=["mcp:secret"])]),
            backend=FakeBackend(),
        )
        result = center.call(
            "srv", "echo", {"text": "x"}, user=_user(is_superuser=True),
        )
        assert result.ok is True

    def test_high_risk_requires_admin(self) -> None:
        center = MCPToolCenter(
            _settings(servers=[_server(risk_level="high")]),
            backend=FakeBackend(),
        )
        with pytest.raises(MCPPermissionError):
            center.call("srv", "echo", {}, user=_user())
        result = center.call(
            "srv", "echo", {}, user=_user(roles=("admin",)),
        )
        assert result.ok is True

    def test_retry_then_success(self) -> None:
        backend = FakeBackend()
        backend.fail_calls = 1
        center = MCPToolCenter(
            _settings(servers=[_server(max_retries=1)]), backend=backend,
        )
        result = center.call("srv", "echo", {"text": "x"})
        assert result.ok is True
        assert result.attempts == 2

    def test_circuit_breaker_opens_and_recovers(self) -> None:
        now = [1000.0]
        backend = FakeBackend()
        backend.fail_calls = 2
        center = MCPToolCenter(
            _settings(
                servers=[_server(max_retries=0)],
                failure_threshold=2,
                circuit_cooldown_seconds=10,
            ),
            backend=backend,
            clock=lambda: now[0],
        )
        first = center.call("srv", "echo", {})
        second = center.call("srv", "echo", {})
        assert first.ok is False
        assert second.ok is False
        with pytest.raises(MCPCircuitOpenError):
            center.call("srv", "echo", {})

        now[0] += 11
        recovered = center.call("srv", "echo", {"text": "back"})
        assert recovered.ok is True


class TestRoutes:
    def _center(self, settings: MCPSettings, backend: FakeBackend) -> MCPToolCenter:
        return MCPToolCenter(settings, backend=backend)

    def test_routes_list_and_call(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import mcp as mcp_route

        center = self._center(_settings(), FakeBackend())
        monkeypatch.setattr(mcp_route, "get_tool_center", lambda: center)

        servers = mcp_route.list_mcp_servers(refresh=True, user=_user())
        assert servers[0].name == "srv"

        tools = mcp_route.list_mcp_tools(refresh=True, user=_user())
        assert tools[0].qualified_name == "srv.echo"

        response = mcp_route.call_mcp_tool(
            mcp_route.MCPCallRequest(
                server="srv", tool="echo", arguments={"text": "hi"},
            ),
            user=_user(),
        )
        assert response.ok is True

        audit = mcp_route.list_mcp_audit(limit=10, user=_user(roles=("auditor",)))
        assert audit[0].tool == "echo"

    def test_disabled_call_maps_to_503(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import mcp as mcp_route

        center = self._center(_settings(enabled=False), FakeBackend())
        monkeypatch.setattr(mcp_route, "get_tool_center", lambda: center)
        with pytest.raises(HTTPException) as excinfo:
            mcp_route.call_mcp_tool(
                mcp_route.MCPCallRequest(server="srv", tool="echo"),
                user=_user(),
            )
        assert excinfo.value.status_code == 503

    def test_permission_error_maps_to_403(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import mcp as mcp_route

        center = self._center(
            _settings(servers=[_server(permissions=["mcp:secret"])]),
            FakeBackend(),
        )
        monkeypatch.setattr(mcp_route, "get_tool_center", lambda: center)
        with pytest.raises(HTTPException) as excinfo:
            mcp_route.call_mcp_tool(
                mcp_route.MCPCallRequest(server="srv", tool="echo"),
                user=_user(),
            )
        assert excinfo.value.status_code == 403


class TestAppWiring:
    def test_disabled_routes_are_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.api.routes import mcp as mcp_route

        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("EAE_AUTH_MODE", "off")
        monkeypatch.setenv("MCP_ENABLED", "false")
        import src.api.main as main_module

        monkeypatch.setattr(main_module, "_create_employee", lambda: object())
        mcp_route.reset_tool_center()
        try:
            with TestClient(main_module.create_app()) as client:
                servers = client.get("/api/mcp/servers")
                assert servers.status_code == 200
                assert servers.json() == []

                tools = client.get("/api/mcp/tools")
                assert tools.status_code == 200
                assert tools.json() == []

                called = client.post(
                    "/api/mcp/call", json={"server": "srv", "tool": "echo"},
                )
                assert called.status_code == 503
        finally:
            mcp_route.reset_tool_center()
