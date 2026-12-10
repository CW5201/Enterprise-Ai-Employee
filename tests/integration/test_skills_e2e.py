"""Phase 3.2 real end-to-end tests for the four built-in skills.

No tool call is mocked here:

- SQL / analysis / chart / report run against the real DuckDB WWI database and
  the real internal tools;
- tasks and calendar go through a real local HTTP service over the wire;
- email goes through a real local SMTP sink over the wire;
- the default gate must block every high-risk write before it happens.
"""

from __future__ import annotations

import json
import socketserver
import threading
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlparse

import pytest

from src.core.config_loader import SkillSettings
from src.core.sql_executor import default_database_path
from src.skills import (
    AllowAllApprovalGate,
    CallableCapabilityProvider,
    CapabilityRegistry,
    SkillEngine,
)
from src.skills.builtin import build_builtin_registry
from src.skills.providers import (
    CalendarProvider,
    EmailProvider,
    TaskOverdueProvider,
    TasksProvider,
)
from src.skills.providers.internal import (
    AnalysisProvider,
    ChartProvider,
    MetricsVerificationProvider,
    ReportProvider,
    SqlQueryProvider,
    TextRenderProvider,
)

pytestmark = pytest.mark.integration


# ---------------------------------------------------------------------------
# Real local HTTP service (tasks + calendar)
# ---------------------------------------------------------------------------

TASKS = [
    {
        "id": "task-old",
        "status": "running",
        "question": "旧任务：整理季度经营数据",
        "created_at": "2026-01-01T09:00:00+00:00",
    },
    {
        "id": "task-overdue",
        "status": "overdue",
        "question": "逾期任务：提交供应商对账单",
        "created_at": "2026-02-01T09:00:00+00:00",
    },
    {
        "id": "task-done",
        "status": "completed",
        "question": "已完成任务",
        "created_at": "2026-01-01T09:00:00+00:00",
    },
]


class _HttpState:
    def __init__(self) -> None:
        self.requests: list[tuple[str, str, Any]] = []
        self.events: list[dict[str, Any]] = []
        self.created_events: list[dict[str, Any]] = []
        self.created_tasks: list[dict[str, Any]] = []


def _handler(state: _HttpState) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            parsed = urlparse(self.path)
            state.requests.append(("GET", parsed.path, parsed.query))
            if parsed.path == "/tasks":
                self._json(200, {"tasks": TASKS})
            elif parsed.path.startswith("/tasks/"):
                task_id = parsed.path.rsplit("/", 1)[-1]
                found = next((t for t in TASKS if t["id"] == task_id), None)
                if found is None:
                    self._json(404, {"detail": "not found"})
                else:
                    self._json(200, found)
            elif parsed.path == "/events":
                self._json(200, {"events": state.events})
            else:
                self._json(404, {"detail": "not found"})

        def do_POST(self) -> None:  # noqa: N802 - http.server API
            parsed = urlparse(self.path)
            length = int(self.headers.get("Content-Length", "0") or 0)
            raw = self.rfile.read(length) if length else b"{}"
            body = json.loads(raw.decode("utf-8"))
            state.requests.append(("POST", parsed.path, body))
            if parsed.path == "/tasks":
                created = {"id": f"created-{len(state.created_tasks) + 1}", **body}
                state.created_tasks.append(created)
                self._json(201, created)
            elif parsed.path == "/events":
                created = {"id": f"event-{len(state.created_events) + 1}", **body}
                state.created_events.append(created)
                self._json(201, created)
            else:
                self._json(404, {"detail": "not found"})

        def _json(self, status: int, payload: Any) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args: Any) -> None:
            return None

    return Handler


@pytest.fixture()
def http_service() -> Any:
    state = _HttpState()
    server = ThreadingHTTPServer(("127.0.0.1", 0), _handler(state))
    server.daemon_threads = True
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        yield state, base
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ---------------------------------------------------------------------------
# Real local SMTP sink
# ---------------------------------------------------------------------------


class _SmtpSink:
    def __init__(self) -> None:
        self.messages: list[str] = []
        outer = self

        class Handler(socketserver.StreamRequestHandler):
            def handle(self) -> None:
                self.wfile.write(b"220 eae-test-smtp\r\n")
                in_data = False
                buffer: list[bytes] = []
                while True:
                    line = self.rfile.readline()
                    if not line:
                        return
                    if in_data:
                        if line in (b".\r\n", b".\n"):
                            outer.messages.append(
                                b"".join(buffer).decode("utf-8", errors="replace"),
                            )
                            buffer = []
                            in_data = False
                            self.wfile.write(b"250 OK\r\n")
                        else:
                            if line.startswith(b".."):
                                line = line[1:]
                            buffer.append(line)
                        continue
                    command = line.decode("utf-8", errors="replace").strip().upper()
                    if command.startswith(("EHLO", "HELO")):
                        self.wfile.write(b"250-eae-test-smtp\r\n250 OK\r\n")
                    elif command.startswith("DATA"):
                        self.wfile.write(b"354 End data with <CR><LF>.<CR><LF>\r\n")
                        in_data = True
                    elif command.startswith("QUIT"):
                        self.wfile.write(b"221 Bye\r\n")
                        return
                    else:
                        self.wfile.write(b"250 OK\r\n")

        self._server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]

    def __enter__(self) -> _SmtpSink:
        self._thread = threading.Thread(
            target=self._server.serve_forever, daemon=True,
        )
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


# ---------------------------------------------------------------------------
# Engine wiring
# ---------------------------------------------------------------------------


def _capabilities(base_url: str, smtp_port: int) -> CapabilityRegistry:
    capabilities = CapabilityRegistry()
    capabilities.register("sql.query", SqlQueryProvider())
    capabilities.register("analysis.compute", AnalysisProvider())
    capabilities.register("chart.build", ChartProvider())
    capabilities.register("report.assemble", ReportProvider())
    capabilities.register("verification.check", MetricsVerificationProvider())
    capabilities.register("text.render", TextRenderProvider())

    tasks = TasksProvider(base_url=base_url)
    capabilities.register(
        "tasks.list",
        CallableCapabilityProvider(lambda **kwargs: tasks.list_tasks(**kwargs)),
    )
    capabilities.register(
        "tasks.create",
        CallableCapabilityProvider(lambda **kwargs: tasks.create_task(**kwargs)),
    )
    capabilities.register("tasks.overdue", TaskOverdueProvider())

    calendar = CalendarProvider(base_url=base_url)
    capabilities.register(
        "calendar.list",
        CallableCapabilityProvider(lambda **kwargs: calendar.list_events(**kwargs)),
    )
    capabilities.register(
        "calendar.create",
        CallableCapabilityProvider(lambda **kwargs: calendar.create_event(**kwargs)),
    )

    capabilities.register(
        "email.send",
        EmailProvider(
            host="127.0.0.1",
            port=smtp_port,
            sender="bot@eae.local",
            tls=False,
        ),
    )
    return capabilities


def _engine(
    capabilities: CapabilityRegistry,
    gate: Any = None,
) -> SkillEngine:
    return SkillEngine(
        build_builtin_registry(),
        capabilities,
        SkillSettings(enabled=True, audit_limit=500),
        approval_gate=gate or None,
    )


def _parse_message(raw: str) -> Any:
    return BytesParser(policy=policy.default).parsebytes(raw.encode("utf-8"))


@pytest.fixture(scope="module", autouse=True)
def _require_wwi() -> None:
    if not default_database_path().exists():
        pytest.skip("data/runtime/wwi.duckdb is missing; run scripts/import_wwi.py")


# ---------------------------------------------------------------------------
# Read-only skills run end to end on real infrastructure
# ---------------------------------------------------------------------------


class TestReadSkills:
    def test_weekly_report_real_duckdb(self) -> None:
        engine = _engine(_capabilities("http://127.0.0.1:9", 1025))
        result = engine.run("weekly_report", {})
        assert result.ok is True, result.error
        assert result.output["weekly_sales"]["row_count"] > 0
        growth = result.output["growth"]["result"]
        assert growth["growth_rate"] is not None
        markdown = result.output["report"]["report_markdown"]
        assert "周销售额" in markdown
        assert "增长分析" in markdown
        # Email was conditional and not requested.
        notify = next(step for step in result.steps if step.step_id == "notify")
        assert notify.status == "skipped"

    def test_business_analysis_real_duckdb(self) -> None:
        engine = _engine(_capabilities("http://127.0.0.1:9", 1025))
        result = engine.run("business_analysis", {"top_n": 5})
        assert result.ok is True, result.error
        assert result.output["top_customers"]["row_count"] > 0
        verification = result.output["verify"]
        assert verification["status"] == "supported"
        assert result.output["top_n"]["result"]["rows"]
        assert "校验结论" in result.output["report"]["report_markdown"]


# ---------------------------------------------------------------------------
# Write skills: default gate blocks every side effect
# ---------------------------------------------------------------------------


class TestApprovalGate:
    def test_weekly_email_is_blocked_by_default(
        self, http_service: Any,
    ) -> None:
        state, base = http_service
        with _SmtpSink() as smtp:
            engine = _engine(_capabilities(base, smtp.port))
            result = engine.run(
                "weekly_report",
                {"send_email": True, "recipient": "boss@example.com"},
            )
            assert result.status == "approval_required"
            assert result.approval_required is True
            notify = next(step for step in result.steps if step.step_id == "notify")
            assert notify.status == "approval_required"
            assert smtp.messages == []
            assert state.created_tasks == []

    def test_meeting_management_blocks_before_calendar_create(
        self, http_service: Any,
    ) -> None:
        state, base = http_service
        with _SmtpSink() as smtp:
            engine = _engine(_capabilities(base, smtp.port))
            result = engine.run(
                "meeting_management",
                {
                    "title": "季度经营复盘",
                    "start": "2026-12-11T09:00:00+08:00",
                    "end": "2026-12-11T10:00:00+08:00",
                    "attendees": "a@example.com,b@example.com",
                    "description": "复盘 Q4 销售",
                },
            )
            assert result.status == "approval_required"
            assert [r for r in state.requests if r[0] == "GET"]
            assert state.created_events == []
            assert state.created_tasks == []
            assert smtp.messages == []

    def test_task_followup_blocks_before_email(
        self, http_service: Any,
    ) -> None:
        state, base = http_service
        with _SmtpSink() as smtp:
            engine = _engine(_capabilities(base, smtp.port))
            result = engine.run(
                "task_followup",
                {
                    "recipient": "ops@example.com",
                    "as_of": "2026-12-10T00:00:00+00:00",
                },
            )
            assert result.status == "approval_required"
            overdue = result.output["overdue"]
            assert overdue["count"] == 2
            reminder = next(
                step for step in result.steps if step.step_id == "reminder"
            )
            assert reminder.status == "approval_required"
            assert smtp.messages == []


# ---------------------------------------------------------------------------
# Explicitly approved gate: writes really happen over HTTP / SMTP
# ---------------------------------------------------------------------------


class TestApprovedWrites:
    def test_weekly_email_sends_after_approval(
        self, http_service: Any,
    ) -> None:
        _state, base = http_service
        with _SmtpSink() as smtp:
            engine = _engine(
                _capabilities(base, smtp.port), AllowAllApprovalGate(),
            )
            result = engine.run(
                "weekly_report",
                {"send_email": True, "recipient": "boss@example.com"},
            )
            assert result.ok is True, result.error
            assert len(smtp.messages) == 1
            message = _parse_message(smtp.messages[0])
            assert "boss@example.com" in message["To"]
            assert "周报" in message["Subject"]
            assert "周销售额" in message.get_content()

    def test_meeting_management_writes_event_task_and_email(
        self, http_service: Any,
    ) -> None:
        state, base = http_service
        with _SmtpSink() as smtp:
            engine = _engine(
                _capabilities(base, smtp.port), AllowAllApprovalGate(),
            )
            result = engine.run(
                "meeting_management",
                {
                    "title": "供应商沟通会",
                    "start": "2026-12-12T14:00:00+08:00",
                    "end": "2026-12-12T15:00:00+08:00",
                    "attendees": "buyer@example.com",
                    "description": "讨论交付计划",
                },
            )
            assert result.ok is True, result.error
            assert len(state.created_events) == 1
            assert state.created_events[0]["title"] == "供应商沟通会"
            assert len(state.created_tasks) == 1
            assert "供应商沟通会" in state.created_tasks[0]["question"]
            assert len(smtp.messages) == 1
            message = _parse_message(smtp.messages[0])
            assert "buyer@example.com" in message["To"]
            assert message["Subject"] == "会议邀请：供应商沟通会"
            assert "供应商沟通会" in message.get_content()

    def test_task_followup_sends_after_approval(
        self, http_service: Any,
    ) -> None:
        _state, base = http_service
        with _SmtpSink() as smtp:
            engine = _engine(
                _capabilities(base, smtp.port), AllowAllApprovalGate(),
            )
            result = engine.run(
                "task_followup",
                {
                    "recipient": "ops@example.com",
                    "as_of": "2026-12-10T00:00:00+00:00",
                },
            )
            assert result.ok is True, result.error
            assert len(smtp.messages) == 1
            message = _parse_message(smtp.messages[0])
            assert message["Subject"] == "任务催办提醒（2 项）"
            assert "task-old" in message.get_content()
