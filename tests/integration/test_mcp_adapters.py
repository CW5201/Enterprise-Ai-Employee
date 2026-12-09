"""Phase 2.3 real stdio integration tests for task / email / calendar adapters.

Opt in with::

    $env:MCP_INTEGRATION='1'
    python -m pytest tests/integration/test_mcp_adapters.py -q
"""

from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from src.core.config_loader import MCPServerSettings, MCPSettings
from src.mcp.models import MCPCallResult
from src.mcp.registry import MCPToolCenter

if os.environ.get("MCP_INTEGRATION") != "1":
    pytest.skip(
        "set MCP_INTEGRATION=1 to spawn the task / email / calendar MCP servers",
        allow_module_level=True,
    )

_ROOT = Path(__file__).resolve().parents[2]
_USER = {"username": "tester"}


def _center(module: str, env: dict[str, str]) -> MCPToolCenter:
    server = MCPServerSettings(
        name=module.rsplit(".", 1)[-1],
        transport="stdio",
        command=sys.executable,
        args=["-m", module],
        cwd=str(_ROOT),
        env={"PYTHONPATH": str(_ROOT), **env},
        timeout_seconds=30,
    )
    return MCPToolCenter(MCPSettings(enabled=True, servers=[server]))


def _structured(result: MCPCallResult) -> Any:
    data = result.data or {}
    structured = data.get("structured")
    if isinstance(structured, dict) and set(structured) == {"result"}:
        return structured["result"]
    if structured is not None:
        return structured
    content = data.get("content") or []
    if content:
        try:
            return json.loads(content[0])
        except (TypeError, ValueError):
            return content[0]
    return None


class _FakeApiHandler(BaseHTTPRequestHandler):
    """Tiny JSON API used to exercise the HTTP-backed adapters."""

    records: list[dict[str, Any]] = []

    def log_message(self, *args: Any) -> None:
        return None

    def _body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def _send(self, status: int, payload: Any) -> None:
        encoded = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def do_GET(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        self.records.append({"method": "GET", "path": self.path, "body": {}})
        if self.path.startswith("/api/tasks/") and self.path != "/api/tasks/":
            task_id = self.path.rsplit("/", 1)[-1]
            self._send(200, {"id": task_id, "status": "completed"})
            return
        if self.path.startswith("/api/tasks"):
            self._send(200, {"items": [{"id": "task-1"}], "total": 1})
            return
        if self.path.startswith("/api/events"):
            self._send(200, [{"id": "event-1", "title": "Planning"}])
            return
        self._send(404, {"error": "not found"})

    def do_POST(self) -> None:  # noqa: N802 - BaseHTTPRequestHandler API
        body = self._body()
        self.records.append({"method": "POST", "path": self.path, "body": body})
        if self.path.startswith("/api/tasks"):
            self._send(201, {"id": "task-2", **body})
            return
        if self.path.startswith("/api/events"):
            self._send(201, {"id": "event-2", **body})
            return
        self._send(404, {"error": "not found"})


@pytest.fixture()
def fake_api() -> Any:
    _FakeApiHandler.records = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeApiHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}/api"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.mark.integration
class TestTasksAdapter:
    def test_unconfigured_is_explicitly_unavailable(self) -> None:
        center = _center("src.mcp.servers.tasks", {})
        names = {tool.name for tool in center.tools(refresh=True)}
        assert {"task_api_status", "list_tasks", "get_task", "create_task"} <= names

        status = center.call("tasks", "task_api_status", {}, user=_USER)
        assert status.ok is True, status.error
        assert _structured(status)["available"] is False

        listed = center.call("tasks", "list_tasks", {}, user=_USER)
        assert listed.ok is True, listed.error
        payload = _structured(listed)
        assert payload["available"] is False
        assert payload["status"] == "unavailable"

    def test_configured_reads_and_creates(self, fake_api: str) -> None:
        center = _center(
            "src.mcp.servers.tasks", {"EAE_MCP_TASKS_API": fake_api},
        )
        status = center.call("tasks", "task_api_status", {}, user=_USER)
        assert _structured(status)["available"] is True

        listed = center.call(
            "tasks", "list_tasks", {"limit": 5}, user=_USER,
        )
        assert listed.ok is True, listed.error
        assert _structured(listed)["tasks"]["total"] == 1

        fetched = center.call(
            "tasks", "get_task", {"task_id": "task-9"}, user=_USER,
        )
        assert _structured(fetched)["task"]["id"] == "task-9"

        created = center.call(
            "tasks", "create_task", {"question": "Q3 revenue?"}, user=_USER,
        )
        assert created.ok is True, created.error
        assert _structured(created)["task"]["id"] == "task-2"
        assert any(
            record["path"].startswith("/api/tasks")
            and record["body"].get("question") == "Q3 revenue?"
            for record in _FakeApiHandler.records
        )


@pytest.mark.integration
class TestEmailAdapter:
    def test_unconfigured_never_pretends_to_send(self) -> None:
        center = _center("src.mcp.servers.email", {})
        names = {tool.name for tool in center.tools(refresh=True)}
        assert {"email_status", "send_email"} <= names

        status = center.call("email", "email_status", {}, user=_USER)
        assert status.ok is True, status.error
        assert _structured(status)["available"] is False

        sent = center.call(
            "email",
            "send_email",
            {"to": "a@example.com", "subject": "hi", "body": "hello"},
            user=_USER,
        )
        assert sent.ok is True, sent.error
        payload = _structured(sent)
        assert payload["available"] is False
        assert payload["status"] == "unavailable"
        assert payload["sent"] is False


@pytest.mark.integration
class TestCalendarAdapter:
    def test_unconfigured_is_explicitly_unavailable(self) -> None:
        center = _center("src.mcp.servers.calendar", {})
        names = {tool.name for tool in center.tools(refresh=True)}
        assert {"calendar_status", "list_events", "create_event"} <= names

        status = center.call("calendar", "calendar_status", {}, user=_USER)
        assert _structured(status)["available"] is False

        listed = center.call("calendar", "list_events", {}, user=_USER)
        assert listed.ok is True, listed.error
        assert _structured(listed)["status"] == "unavailable"

    def test_configured_lists_and_creates(self, fake_api: str) -> None:
        # The fake API exposes events under /api/events.
        center = _center(
            "src.mcp.servers.calendar", {"EAE_MCP_CALENDAR_URL": fake_api},
        )
        listed = center.call("calendar", "list_events", {}, user=_USER)
        assert listed.ok is True, listed.error
        assert _structured(listed)["events"][0]["id"] == "event-1"

        created = center.call(
            "calendar",
            "create_event",
            {
                "title": "Planning",
                "start": "2026-01-01T09:00:00",
                "end": "2026-01-01T10:00:00",
            },
            user=_USER,
        )
        assert created.ok is True, created.error
        payload = _structured(created)
        assert payload["status"] == "created"
        assert payload["event"]["id"] == "event-2"
