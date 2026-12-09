"""Phase 1.8 department-isolation unit tests (memory backend).

The real PostgreSQL behaviour lives in ``tests/integration/test_department_isolation.py``.
These tests exercise scope resolution, the in-memory stores and the API
dependency wiring without a database.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import HTTPException, Response
from fastapi.testclient import TestClient

from src.auth.scope import DataScope, can_cross_departments, department_for_write

_DEPT_A = "dept-a"
_DEPT_B = "dept-b"

_ALL_PERMISSIONS = [
    "tasks:read",
    "tasks:write",
    "reports:read",
    "audit:read",
]


def _user(
    department_id: str | None,
    *,
    roles: tuple[str, ...] = ("employee",),
    permissions: tuple[str, ...] = tuple(_ALL_PERMISSIONS),
    is_superuser: bool = False,
) -> dict[str, Any]:
    return {
        "id": f"user-{department_id or 'none'}",
        "username": f"user-{department_id or 'none'}",
        "email": None,
        "display_name": "",
        "department_id": department_id,
        "status": "active",
        "is_superuser": is_superuser,
        "roles": list(roles),
        "permissions": list(permissions),
    }


@pytest.fixture(autouse=True)
def _clean_stores() -> Iterator[None]:
    from src.api.routes import audit as audit_route
    from src.api.routes import reports as reports_route
    from src.api.routes import tasks as tasks_route

    tasks_route._tasks.clear()
    tasks_route._tasks_seq = 0
    reports_route._reports.clear()
    reports_route._reports_seq = 0
    audit_route._audit_logs.clear()
    audit_route._audit_seq = 0
    yield
    tasks_route._tasks.clear()
    tasks_route._tasks_seq = 0
    reports_route._reports.clear()
    reports_route._reports_seq = 0
    audit_route._audit_logs.clear()
    audit_route._audit_seq = 0


class TestDataScope:
    def test_anonymous_is_unscoped(self) -> None:
        scope = DataScope.for_user(None)
        assert scope.isolated is False
        assert scope.allows({"department_id": _DEPT_B})

    def test_authenticated_user_is_isolated(self) -> None:
        scope = DataScope.for_user(_user(_DEPT_A))
        assert scope.isolated is True
        assert scope.department_id == _DEPT_A
        assert scope.allows({"department_id": _DEPT_A})
        assert not scope.allows({"department_id": _DEPT_B})
        assert not scope.allows({"department_id": None})

    def test_admin_role_crosses_departments(self) -> None:
        user = _user(_DEPT_A, roles=("admin",), permissions=())
        assert can_cross_departments(user) is True
        assert DataScope.for_user(user).isolated is False

    def test_superuser_crosses_departments(self) -> None:
        user = _user(_DEPT_A, is_superuser=True)
        assert DataScope.for_user(user).isolated is False

    def test_optional_cross_department_permission(self) -> None:
        user = _user(_DEPT_A, permissions=("data:read_all",))
        assert DataScope.for_user(user).isolated is False

    def test_department_for_write(self) -> None:
        assert department_for_write(None) is None
        assert department_for_write(_user(_DEPT_A)) == _DEPT_A


class TestTaskIsolation:
    def test_list_and_detail_are_scoped(self) -> None:
        from src.api.routes import tasks as tasks_route

        a = tasks_route.record_task(
            question="A 部门任务", status="completed", department_id=_DEPT_A,
        )
        b = tasks_route.record_task(
            question="B 部门任务", status="completed", department_id=_DEPT_B,
        )

        response = Response()
        visible = tasks_route.list_tasks(
            response, limit=None, offset=0, status=None, route=None,
            user=_user(_DEPT_A),
        )
        assert [task.id for task in visible] == [a.id]
        assert response.headers["X-Total-Count"] == "1"

        legacy = tasks_route.list_tasks(
            Response(), limit=None, offset=0, status=None, route=None,
        )
        assert {task.id for task in legacy} == {a.id, b.id}

        admin = tasks_route.list_tasks(
            Response(), limit=None, offset=0, status=None, route=None,
            user=_user(_DEPT_A, roles=("admin",), permissions=()),
        )
        assert {task.id for task in admin} == {a.id, b.id}

        with pytest.raises(HTTPException) as excinfo:
            tasks_route.get_task(b.id, user=_user(_DEPT_A))
        assert excinfo.value.status_code == 403

        assert tasks_route.get_task(b.id).id == b.id

    def test_unattributed_rows_are_hidden_from_department_users(self) -> None:
        from src.api.routes import tasks as tasks_route

        legacy = tasks_route.record_task(question="旧任务", status="completed")
        assert tasks_route.list_tasks(
            Response(), limit=None, offset=0, status=None, route=None,
            user=_user(_DEPT_A),
        ) == []
        assert tasks_route.list_tasks(
            Response(), limit=None, offset=0, status=None, route=None,
            user=_user(None),
        )[0].id == legacy.id


class TestReportIsolation:
    def test_list_detail_download_are_scoped(self) -> None:
        from src.api.routes import reports as reports_route

        a = reports_route.record_run_report(
            request_id="req-a", question="A 报告", answer="答案 A",
            department_id=_DEPT_A,
        )
        b = reports_route.record_run_report(
            request_id="req-b", question="B 报告", answer="答案 B",
            department_id=_DEPT_B,
        )

        visible = reports_route.list_reports(
            Response(), limit=None, offset=0, request_id=None,
            user=_user(_DEPT_A),
        )
        assert [report.id for report in visible] == [a.id]

        assert reports_route.get_report(a.id, user=_user(_DEPT_A)).id == a.id
        with pytest.raises(HTTPException) as detail_error:
            reports_route.get_report(b.id, user=_user(_DEPT_A))
        assert detail_error.value.status_code == 403

        with pytest.raises(HTTPException) as download_error:
            reports_route.download_report(b.id, user=_user(_DEPT_A))
        assert download_error.value.status_code == 403

        # Anonymous legacy callers keep the old, unfiltered behaviour.
        assert {
            r.id
            for r in reports_route.list_reports(
                Response(), limit=None, offset=0, request_id=None,
            )
        } == {a.id, b.id}


class TestAuditIsolation:
    def test_list_and_detail_are_scoped(self) -> None:
        from src.api.routes import audit as audit_route

        audit_route.record_tool_calls(
            request_id="req-a", question="A 审计",
            tool_calls=[{"tool": "sql", "ok": True}],
            department_id=_DEPT_A,
        )
        audit_route.record_tool_calls(
            request_id="req-b", question="B 审计",
            tool_calls=[{"tool": "rag", "ok": True}],
            department_id=_DEPT_B,
        )

        visible = audit_route.list_audit(
            Response(), limit=None, offset=0, request_id=None, tool=None,
            ok=None, user=_user(_DEPT_A),
        )
        assert [row.request_id for row in visible] == ["req-a"]

        b_row = audit_route.list_audit(
            Response(), limit=None, offset=0, request_id=None, tool=None,
            ok=None, user=_user(_DEPT_B),
        )[0]
        with pytest.raises(HTTPException) as excinfo:
            audit_route.get_audit(b_row.id, user=_user(_DEPT_A))
        assert excinfo.value.status_code == 403

        assert audit_route.get_audit(b_row.id).request_id == "req-b"


class TestApiWiring:
    def _client(
        self, monkeypatch: pytest.MonkeyPatch, user: dict[str, Any] | None,
    ) -> TestClient:
        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("EAE_AUTH_MODE", "optional")
        import src.api.main as main_module

        monkeypatch.setattr(main_module, "_create_employee", lambda: object())
        if user is not None:
            monkeypatch.setattr(
                "src.auth.service.resolve_token", lambda token: dict(user),
            )
        return TestClient(main_module.create_app())

    def test_authenticated_api_filters_tasks_and_denies_detail(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import tasks as tasks_route

        a = tasks_route.record_task(
            question="A 部门任务", status="completed", department_id=_DEPT_A,
        )
        b = tasks_route.record_task(
            question="B 部门任务", status="completed", department_id=_DEPT_B,
        )
        with self._client(monkeypatch, _user(_DEPT_A)) as client:
            headers = {"Authorization": "Bearer dept-a-token"}
            listed = client.get("/api/tasks", headers=headers)
            assert listed.status_code == 200
            assert [t["id"] for t in listed.json()] == [a.id]
            assert listed.headers["X-Total-Count"] == "1"

            denied = client.get(f"/api/tasks/{b.id}", headers=headers)
            assert denied.status_code == 403

    def test_authenticated_user_without_permission_is_forbidden(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        user = _user(_DEPT_A, permissions=("reports:read",))
        with self._client(monkeypatch, user) as client:
            response = client.get(
                "/api/tasks", headers={"Authorization": "Bearer no-task-read"},
            )
            assert response.status_code == 403

    def test_admin_api_sees_all_departments(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from src.api.routes import tasks as tasks_route

        tasks_route.record_task(
            question="A 部门任务", status="completed", department_id=_DEPT_A,
        )
        tasks_route.record_task(
            question="B 部门任务", status="completed", department_id=_DEPT_B,
        )
        admin = _user(_DEPT_A, roles=("admin",), permissions=(), is_superuser=True)
        with self._client(monkeypatch, admin) as client:
            listed = client.get(
                "/api/tasks", headers={"Authorization": "Bearer admin-token"},
            )
            assert listed.status_code == 200
            assert len(listed.json()) == 2

    def test_post_task_stamps_caller_department(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import src.api.routes.chat as chat_route
        from src.api.routes import tasks as tasks_route

        def _fake_chat(request: Any, body: Any, user: Any = None) -> dict[str, Any]:
            return {
                "answer": "ok", "route": "sql", "intent": "query",
                "latency": {"total_ms": 1.0}, "status": "completed",
                "request_id": body.request_id or "",
            }

        monkeypatch.setattr(chat_route, "chat", _fake_chat)
        with self._client(monkeypatch, _user(_DEPT_A)) as client:
            created = client.post(
                "/api/tasks",
                json={"question": "带部门的任务"},
                headers={"Authorization": "Bearer dept-a-token"},
            )
            assert created.status_code == 201, created.text

        record = tasks_route._tasks[created.json()["id"]]
        assert record["department_id"] == _DEPT_A

