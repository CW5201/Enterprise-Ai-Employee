"""Remote capability providers for the built-in skills (Phase 3.2).

The Task API, calendar service and SMTP relay are intentionally injected as
explicit base URLs / credentials so tests can point them at a real local HTTP /
SMTP server.  An unconfigured provider returns ``ok=False`` with a clear reason;
it never fabricates a created event, task or sent email.
"""

from __future__ import annotations

import smtplib
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any

import httpx

from src.skills.models import CapabilityResult

__all__ = [
    "CalendarProvider",
    "EmailProvider",
    "TaskOverdueProvider",
    "TasksProvider",
]


class _HttpProvider:
    def __init__(
        self,
        *,
        component: str,
        base_url: str = "",
        token: str = "",
        timeout: float = 15.0,
    ) -> None:
        self._component = component
        self._base_url = (base_url or "").strip().rstrip("/")
        self._token = (token or "").strip()
        self._timeout = max(1.0, float(timeout or 15.0))

    @property
    def configured(self) -> bool:
        return bool(self._base_url)

    def _headers(self) -> dict[str, str]:
        if self._token:
            return {"Authorization": f"Bearer {self._token}"}
        return {}

    def _unconfigured(self) -> CapabilityResult:
        return CapabilityResult(
            ok=False,
            error=(
                f"{self._component} capability is not configured; set the "
                f"corresponding EAE_SKILL_{self._component.upper()} endpoint"
            ),
            metadata={"available": False, "status": "unavailable"},
        )

    def _request(self, method: str, path: str, **kwargs: Any) -> CapabilityResult:
        if not self.configured:
            return self._unconfigured()
        url = f"{self._base_url}/{path.lstrip('/')}"
        try:
            with httpx.Client(
                timeout=self._timeout, headers=self._headers(),
            ) as client:
                response = client.request(method, url, **kwargs)
                response.raise_for_status()
                payload = response.json() if response.content else {}
        except httpx.HTTPError as exc:
            return CapabilityResult(
                ok=False,
                error=f"{self._component} request failed: {exc}",
                metadata={"status": "error"},
            )
        return CapabilityResult(ok=True, data=payload)


class TasksProvider(_HttpProvider):
    """Task API adapter (reads + task creation)."""

    def __init__(
        self,
        *,
        base_url: str = "",
        token: str = "",
        timeout: float = 15.0,
    ) -> None:
        super().__init__(
            component="tasks", base_url=base_url, token=token, timeout=timeout,
        )

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        action = str(arguments.get("action", "list") or "list").strip().lower()
        if action == "list":
            return self.list_tasks(
                status=arguments.get("status"),
                limit=arguments.get("limit", 20),
                offset=arguments.get("offset", 0),
            )
        if action == "get":
            return self.get_task(str(arguments.get("task_id", "")))
        if action == "create":
            return self.create_task(str(arguments.get("question", "")))
        return CapabilityResult(ok=False, error=f"unknown tasks action {action!r}")

    def list_tasks(
        self,
        *,
        status: str | None = None,
        limit: Any = 20,
        offset: Any = 0,
    ) -> CapabilityResult:
        params: dict[str, Any] = {
            "limit": max(1, min(int(limit or 20), 200)),
            "offset": max(0, int(offset or 0)),
        }
        if status:
            params["status"] = str(status)
        result = self._request("GET", "/tasks", params=params)
        if not result.ok:
            return result
        payload = result.data
        tasks = payload.get("tasks", []) if isinstance(payload, dict) else payload
        return CapabilityResult(
            ok=True,
            data={"available": True, "tasks": tasks or []},
            metadata={"count": len(tasks or [])},
        )

    def get_task(self, task_id: str) -> CapabilityResult:
        if not task_id.strip():
            return CapabilityResult(ok=False, error="`task_id` must be non-empty")
        result = self._request("GET", f"/tasks/{task_id.strip()}")
        if not result.ok:
            return result
        return CapabilityResult(ok=True, data={"available": True, "task": result.data})

    def create_task(self, question: str) -> CapabilityResult:
        text = (question or "").strip()
        if not text:
            return CapabilityResult(ok=False, error="`question` must be non-empty")
        result = self._request("POST", "/tasks", json={"question": text})
        if not result.ok:
            return result
        return CapabilityResult(ok=True, data={"available": True, "task": result.data})


class CalendarProvider(_HttpProvider):
    """Calendar provider adapter (list + create event)."""

    def __init__(
        self,
        *,
        base_url: str = "",
        token: str = "",
        timeout: float = 15.0,
    ) -> None:
        super().__init__(
            component="calendar", base_url=base_url, token=token, timeout=timeout,
        )

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        action = str(arguments.get("action", "list") or "list").strip().lower()
        if action == "list":
            return self.list_events(
                start=arguments.get("start"),
                end=arguments.get("end"),
            )
        if action == "create":
            return self.create_event(
                title=str(arguments.get("title", "")),
                start=str(arguments.get("start", "")),
                end=str(arguments.get("end", "")),
                description=str(arguments.get("description", "")),
                attendees=arguments.get("attendees"),
            )
        return CapabilityResult(ok=False, error=f"unknown calendar action {action!r}")

    def list_events(
        self,
        *,
        start: str | None = None,
        end: str | None = None,
    ) -> CapabilityResult:
        params: dict[str, str] = {}
        if start:
            params["start"] = str(start)
        if end:
            params["end"] = str(end)
        result = self._request("GET", "/events", params=params)
        if not result.ok:
            return result
        payload = result.data
        events = payload.get("events", []) if isinstance(payload, dict) else payload
        return CapabilityResult(
            ok=True,
            data={"available": True, "events": events or []},
            metadata={"count": len(events or [])},
        )

    def create_event(
        self,
        *,
        title: str,
        start: str,
        end: str,
        description: str = "",
        attendees: Any = None,
    ) -> CapabilityResult:
        name = (title or "").strip()
        starts = (start or "").strip()
        ends = (end or "").strip()
        if not name:
            return CapabilityResult(ok=False, error="`title` must be non-empty")
        if not starts or not ends:
            return CapabilityResult(
                ok=False, error="`start` and `end` must be ISO-8601 timestamps",
            )
        payload: dict[str, Any] = {
            "title": name,
            "start": starts,
            "end": ends,
            "description": (description or "").strip(),
        }
        if attendees:
            payload["attendees"] = attendees
        result = self._request("POST", "/events", json=payload)
        if not result.ok:
            return result
        return CapabilityResult(
            ok=True,
            data={"available": True, "status": "created", "event": result.data},
        )


class EmailProvider:
    """Plain-text SMTP sender with an explicit, injectable configuration."""

    def __init__(
        self,
        *,
        host: str = "",
        port: int = 587,
        user: str = "",
        password: str = "",
        sender: str = "",
        tls: bool = True,
        timeout: float = 15.0,
    ) -> None:
        self._host = (host or "").strip()
        self._port = int(port or 587)
        self._user = (user or "").strip()
        self._password = password or ""
        self._sender = (sender or "").strip()
        self._tls = bool(tls)
        self._timeout = max(1.0, float(timeout or 15.0))

    @property
    def configured(self) -> bool:
        return bool(self._host and self._sender)

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        return self.send_email(
            to=str(arguments.get("to", "")),
            subject=str(arguments.get("subject", "")),
            body=str(arguments.get("body", "")),
        )

    def send_email(self, *, to: str, subject: str, body: str) -> CapabilityResult:
        if not self.configured:
            return CapabilityResult(
                ok=False,
                error=(
                    "email capability is not configured; set "
                    "EAE_SKILL_EMAIL_HOST and EAE_SKILL_EMAIL_FROM"
                ),
                metadata={"available": False, "sent": False},
            )
        recipients = _recipients(to)
        if recipients is None:
            return CapabilityResult(
                ok=False, error="`to` must contain at least one email address",
                metadata={"sent": False},
            )
        message = EmailMessage()
        message["From"] = self._sender
        message["To"] = ", ".join(recipients)
        message["Subject"] = (subject or "").strip() or "(no subject)"
        message["Date"] = formatdate(localtime=True)
        message["Message-ID"] = make_msgid(domain="eae.local")
        message.set_content(body or "")
        try:
            with smtplib.SMTP(
                self._host, self._port, timeout=self._timeout,
            ) as client:
                if self._tls:
                    client.starttls()
                if self._user:
                    client.login(self._user, self._password)
                client.send_message(message)
        except (OSError, smtplib.SMTPException) as exc:
            return CapabilityResult(
                ok=False, error=f"email delivery failed: {exc}",
                metadata={"sent": False},
            )
        return CapabilityResult(
            ok=True,
            data={
                "available": True,
                "status": "sent",
                "sent": True,
                "message_id": str(message["Message-ID"]),
                "to": str(message["To"]),
                "subject": str(message["Subject"]),
            },
        )


class TaskOverdueProvider:
    """Identify overdue / stuck tasks from a task list (no side effects)."""

    TERMINAL = {"completed", "completed_no_evidence", "clarification", "cancelled"}
    OVERDUE_STATUSES = {"overdue", "failed", "blocked"}
    ACTIVE_STATUSES = {"running", "pending", "queued", "retrying"}

    def call(
        self,
        arguments: dict[str, Any],
        *,
        user: dict[str, Any] | None = None,
    ) -> CapabilityResult:
        tasks = arguments.get("tasks") or []
        if isinstance(tasks, dict):
            tasks = tasks.get("tasks", [])
        if not isinstance(tasks, list):
            return CapabilityResult(ok=False, error="`tasks` must be a list")
        try:
            as_of = _parse_datetime(arguments.get("as_of")) or datetime.now(UTC)
            max_age_hours = float(arguments.get("max_age_hours", 24) or 24)
        except (TypeError, ValueError) as exc:
            return CapabilityResult(ok=False, error=f"invalid time window: {exc}")

        overdue: list[dict[str, Any]] = []
        for task in tasks:
            if not isinstance(task, dict):
                continue
            status = str(task.get("status", "") or "").lower()
            if status in self.TERMINAL or not status:
                continue
            age_hours = _task_age_hours(task, as_of)
            is_overdue = status in self.OVERDUE_STATUSES or (
                status in self.ACTIVE_STATUSES
                and age_hours is not None
                and age_hours > max_age_hours
            )
            if is_overdue:
                overdue.append(
                    {
                        "task_id": task.get("id") or task.get("task_id"),
                        "status": status,
                        "question": task.get("question", ""),
                        "age_hours": round(age_hours, 1) if age_hours is not None else None,
                    }
                )

        summary = "；".join(
            f"{item.get('task_id') or '?'}: {str(item.get('question') or '')[:60]}"
            for item in overdue
        ) or "无逾期任务"
        return CapabilityResult(
            ok=True,
            data={
                "count": len(overdue),
                "tasks": overdue,
                "summary": summary,
                "as_of": as_of.isoformat(),
                "max_age_hours": max_age_hours,
            },
        )


def _recipients(to: str) -> list[str] | None:
    parts = [part.strip() for part in (to or "").replace(";", ",").split(",")]
    recipients = [part for part in parts if part and "@" in part]
    return recipients or None


def _parse_datetime(value: Any) -> datetime | None:
    text = str(value or "").strip()
    if not text:
        return None
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed


def _task_age_hours(task: dict[str, Any], as_of: datetime) -> float | None:
    raw = task.get("created_at") or task.get("updated_at")
    if not raw:
        return None
    try:
        created = _parse_datetime(raw)
    except ValueError:
        return None
    if created is None:
        return None
    return max(0.0, (as_of - created).total_seconds() / 3600.0)
