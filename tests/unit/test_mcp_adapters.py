"""Phase 2.3 unit tests for task / email / calendar MCP adapters."""

from __future__ import annotations

from typing import Any

import pytest

from src.core.config_loader import MCPServerSettings, MCPSettings
from src.mcp.registry import MCPToolCenter


class _FakeBackend:
    def __init__(self, tools: list[dict[str, Any]]) -> None:
        self._tools = tools

    def list_tools(self, server: MCPServerSettings) -> list[dict[str, Any]]:
        return list(self._tools)

    def call_tool(
        self, server: MCPServerSettings, name: str, arguments: dict[str, Any],
    ) -> dict[str, Any]:
        return {"is_error": False, "content": ["ok"]}

    def ping(self, server: MCPServerSettings) -> bool:
        return True


def _server(**overrides: Any) -> MCPServerSettings:
    defaults: dict[str, Any] = {
        "name": "srv",
        "transport": "stdio",
        "command": "python",
        "risk_level": "low",
        "permissions": ["tasks:read"],
    }
    defaults.update(overrides)
    return MCPServerSettings(**defaults)


class TestToolOverrides:
    def test_from_dict_normalises_overrides(self) -> None:
        settings = MCPSettings.from_dict(
            {
                "enabled": True,
                "servers": [
                    {
                        "name": "email",
                        "tool_overrides": {
                            "send_email": {
                                "risk_level": "HIGH",
                                "permissions": ["tasks:write"],
                                "ignored": "x",
                            },
                            "email_status": {"risk_level": "bogus"},
                            "": {"risk_level": "high"},
                            "not-a-dict": "high",
                        },
                    }
                ],
            }
        )
        server = settings.servers[0]
        assert server.tool_overrides == {
            "send_email": {
                "risk_level": "high",
                "permissions": ["tasks:write"],
            }
        }

    def test_registry_applies_per_tool_override(self) -> None:
        backend = _FakeBackend(
            [
                {"name": "read", "description": "", "input_schema": {}},
                {"name": "send", "description": "", "input_schema": {}},
            ]
        )
        center = MCPToolCenter(
            MCPSettings(
                enabled=True,
                servers=[
                    _server(
                        tool_overrides={
                            "send": {
                                "risk_level": "high",
                                "permissions": ["tasks:write"],
                            }
                        }
                    )
                ],
            ),
            backend=backend,
        )
        tools = {tool.name: tool for tool in center.tools(refresh=True)}
        assert tools["read"].risk_level == "low"
        assert tools["read"].permissions == ("tasks:read",)
        assert tools["send"].risk_level == "high"
        assert tools["send"].permissions == ("tasks:write",)

    def test_call_uses_override_for_admin_gate(self) -> None:
        backend = _FakeBackend([{"name": "send", "input_schema": {}}])
        center = MCPToolCenter(
            MCPSettings(
                enabled=True,
                servers=[
                    _server(
                        tool_overrides={"send": {"risk_level": "high"}},
                    )
                ],
            ),
            backend=backend,
        )
        user = {
            "username": "tester",
            "roles": ["employee"],
            "permissions": ["tasks:read"],
            "is_superuser": False,
        }
        from src.mcp.errors import MCPPermissionError

        with pytest.raises(MCPPermissionError):
            center.call("srv", "send", {}, user=user)


class TestTasksAdapter:
    def test_status_unconfigured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.mcp.servers import tasks

        monkeypatch.delenv("EAE_MCP_TASKS_API", raising=False)
        status = tasks.task_api_status()
        assert status["available"] is False
        assert status["status"] == "unavailable"

    def test_tools_unconfigured_do_not_raise(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.mcp.servers import tasks

        monkeypatch.delenv("EAE_MCP_TASKS_API", raising=False)
        listed = tasks.list_tasks()
        assert listed["available"] is False
        assert listed["status"] == "unavailable"

        got = tasks.get_task("task-1")
        assert got["available"] is False

    def test_status_configured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.mcp.servers import tasks

        monkeypatch.setenv("EAE_MCP_TASKS_API", "http://127.0.0.1:9/api/")
        monkeypatch.setenv("EAE_MCP_TASKS_TOKEN", "token")
        status = tasks.task_api_status()
        assert status["available"] is True
        assert status["base_url"] == "http://127.0.0.1:9/api"
        assert status["authenticated"] is True


class _FakeSMTP:
    instances: list[_FakeSMTP] = []

    def __init__(self, host: str, port: int, timeout: float) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.started_tls = False
        self.login_args: tuple[str, str] | None = None
        self.sent: list[Any] = []
        _FakeSMTP.instances.append(self)

    def __enter__(self) -> _FakeSMTP:
        return self

    def __exit__(self, *exc: Any) -> None:
        return None

    def starttls(self) -> None:
        self.started_tls = True

    def login(self, user: str, password: str) -> None:
        self.login_args = (user, password)

    def send_message(self, message: Any) -> None:
        self.sent.append(message)


class TestEmailAdapter:
    def _config(self) -> dict[str, Any]:
        return {
            "host": "smtp.example.com",
            "port": 587,
            "user": "bot",
            "password": "secret",
            "sender": "bot@example.com",
            "tls": True,
            "timeout": 5.0,
        }

    def test_status_unconfigured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.mcp.servers import email

        monkeypatch.delenv("EAE_MCP_EMAIL_HOST", raising=False)
        monkeypatch.delenv("EAE_MCP_EMAIL_FROM", raising=False)
        status = email.email_status()
        assert status["available"] is False
        assert status["status"] == "unavailable"

    def test_send_unconfigured_never_claims_sent(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.mcp.servers import email

        monkeypatch.delenv("EAE_MCP_EMAIL_HOST", raising=False)
        monkeypatch.delenv("EAE_MCP_EMAIL_FROM", raising=False)
        result = email.send_email("a@example.com", "hi", "body")
        assert result["available"] is False
        assert result["status"] == "unavailable"
        assert result["sent"] is False

    def test_deliver_email_uses_smtp(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.mcp.servers import email

        _FakeSMTP.instances.clear()
        monkeypatch.setattr(email.smtplib, "SMTP", _FakeSMTP)
        result = email.deliver_email(
            self._config(), "a@example.com, b@example.com", "Hi", "Body",
        )
        assert result["sent"] is True
        assert result["to"] == "a@example.com, b@example.com"
        client = _FakeSMTP.instances[-1]
        assert client.started_tls is True
        assert client.login_args == ("bot", "secret")
        assert len(client.sent) == 1
        assert client.sent[0]["Subject"] == "Hi"

    def test_recipients_validation(self) -> None:
        from src.mcp.servers import email

        with pytest.raises(ValueError):
            email._recipients("not-an-address")
        assert email._recipients("a@example.com; b@example.com") == [
            "a@example.com",
            "b@example.com",
        ]


class TestCalendarAdapter:
    def test_status_unconfigured(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from src.mcp.servers import calendar

        monkeypatch.delenv("EAE_MCP_CALENDAR_URL", raising=False)
        status = calendar.calendar_status()
        assert status["available"] is False
        assert status["status"] == "unavailable"

    def test_list_and_create_unconfigured(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.mcp.servers import calendar

        monkeypatch.delenv("EAE_MCP_CALENDAR_URL", raising=False)
        assert calendar.list_events()["available"] is False
        created = calendar.create_event(
            "Standup", "2026-01-01T09:00:00", "2026-01-01T09:15:00",
        )
        assert created["available"] is False
        assert created.get("status") == "unavailable"

    def test_event_payload_validation(self) -> None:
        from src.mcp.servers import calendar

        payload = calendar.event_payload(
            " Standup ", "2026-01-01T09:00:00", "2026-01-01T09:15:00",
        )
        assert payload["title"] == "Standup"
        with pytest.raises(ValueError):
            calendar.event_payload(
                "", "2026-01-01T09:00:00", "2026-01-01T09:15:00",
            )
        with pytest.raises(ValueError):
            calendar.event_payload("x", "", "")
