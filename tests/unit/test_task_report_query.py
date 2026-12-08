"""Phase 1.3 unit tests: Task / Report query parameters (memory backend).

The defaults must stay identical to the Phase 6 behaviour: no query
parameters returns the full newest-first list.  PostgreSQL parity is covered by
``tests/integration/test_task_report_persistence.py``.
"""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
    monkeypatch.setenv("TASK_STORE_BACKEND", "memory")
    monkeypatch.setenv("REPORT_STORE_BACKEND", "memory")

    from src.api.main import create_app
    from src.api.routes import reports as reports_route
    from src.api.routes import tasks as tasks_route

    tasks_route._tasks.clear()
    reports_route._reports.clear()
    with TestClient(create_app()) as test_client:
        yield test_client
    tasks_route._tasks.clear()
    reports_route._reports.clear()


def _seed_tasks() -> list:
    from src.api.routes.tasks import record_task

    first = record_task(
        question="Q1", status="completed", route="sql", answer="A1", latency_ms=1.0,
    )
    second = record_task(
        question="Q2", status="completed", route="rag", answer="A2", latency_ms=2.0,
    )
    third = record_task(
        question="Q3", status="failed", route="sql", answer="", latency_ms=3.0,
    )
    return [first, second, third]


@pytest.mark.unit
class TestTaskQuery:
    def test_default_returns_full_newest_first_list(self, client: TestClient) -> None:
        first, second, third = _seed_tasks()
        response = client.get("/api/tasks")
        assert response.status_code == 200
        assert [t["id"] for t in response.json()] == [
            third.id, second.id, first.id,
        ]
        assert response.headers["X-Total-Count"] == "3"

    def test_limit_and_offset(self, client: TestClient) -> None:
        first, second, third = _seed_tasks()
        page = client.get("/api/tasks", params={"limit": 1, "offset": 1})
        assert page.status_code == 200
        assert [t["id"] for t in page.json()] == [second.id]
        assert page.headers["X-Total-Count"] == "3"

    def test_status_and_route_filters(self, client: TestClient) -> None:
        first, second, third = _seed_tasks()
        completed = client.get("/api/tasks", params={"status": "completed"})
        assert {t["id"] for t in completed.json()} == {first.id, second.id}
        assert completed.headers["X-Total-Count"] == "2"

        sql = client.get("/api/tasks", params={"route": "sql"})
        assert {t["id"] for t in sql.json()} == {first.id, third.id}

        combined = client.get(
            "/api/tasks", params={"status": "completed", "route": "sql"},
        )
        assert [t["id"] for t in combined.json()] == [first.id]

    def test_offset_past_end_returns_empty_but_keeps_total(
        self, client: TestClient,
    ) -> None:
        _seed_tasks()
        response = client.get("/api/tasks", params={"offset": 99})
        assert response.json() == []
        assert response.headers["X-Total-Count"] == "3"

    @pytest.mark.parametrize(
        "params",
        [
            {"limit": 0},
            {"limit": 201},
            {"offset": -1},
        ],
    )
    def test_invalid_query_parameters_are_rejected(
        self, client: TestClient, params: dict,
    ) -> None:
        _seed_tasks()
        assert client.get("/api/tasks", params=params).status_code == 422


@pytest.mark.unit
class TestReportQuery:
    def test_default_and_request_id_filter(self, client: TestClient) -> None:
        from src.api.routes.reports import record_run_report

        first = record_run_report(request_id="req-1", question="Q1", answer="A1")
        second = record_run_report(request_id="req-2", question="Q2", answer="A2")
        third = record_run_report(request_id="req-2", question="Q3", answer="A3")

        all_reports = client.get("/api/reports")
        assert [r["id"] for r in all_reports.json()] == [
            third.id, second.id, first.id,
        ]
        assert all_reports.headers["X-Total-Count"] == "3"

        filtered = client.get("/api/reports", params={"request_id": "req-2"})
        assert [r["id"] for r in filtered.json()] == [third.id, second.id]
        assert filtered.headers["X-Total-Count"] == "2"

    def test_pagination_does_not_change_listing_payload(
        self, client: TestClient,
    ) -> None:
        from src.api.routes.reports import record_run_report

        first = record_run_report(request_id="req-1", question="Q1", answer="A1")
        second = record_run_report(request_id="req-2", question="Q2", answer="A2")

        page = client.get("/api/reports", params={"limit": 1, "offset": 1})
        assert [r["id"] for r in page.json()] == [first.id]
        assert "markdown" not in page.json()[0]
        # Detail still ships the body.
        detail = client.get(f"/api/reports/{second.id}").json()
        assert "markdown" in detail
