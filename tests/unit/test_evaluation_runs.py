"""Phase 6.5 Evaluation Center runs: store, executor and API.

The executor is exercised with an injected predictor so these tests stay fast
and deterministic; the real Phase 5 harness is covered by the offline smoke run
in ``tests/integration/test_evaluation_runs.py``.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.evaluation import run_executor
from src.evaluation.run_executor import execute_run
from src.evaluation.run_store import InMemoryEvaluationRunStore, reset_run_store

pytestmark = pytest.mark.unit


def _run_record(run_id: str = "run-1", **overrides: object) -> dict:
    record: dict = {
        "id": run_id,
        "department_id": None,
        "system": "A_full",
        "kind": "system",
        "dataset": "data/eval/enterprise_tasks.jsonl",
        "status": "queued",
        "offline": True,
        "task_limit": 2,
        "total_tasks": 0,
        "completed_tasks": 0,
        "failed_tasks": 0,
        "summary": {},
        "error": None,
        "requested_by": "tester",
        "created_at": "2026-12-13T00:00:00Z",
        "started_at": None,
        "completed_at": None,
    }
    record.update(overrides)
    return record


def _case(index: int, *, success: bool = True, **overrides: object) -> dict:
    record: dict = {
        "case_index": index,
        "task_id": f"t{index}",
        "task_type": "sql",
        "difficulty": "easy",
        "success": success,
        "route_correct": success,
        "tool_f1": 1.0 if success else 0.0,
        "answer_exact": success,
        "any_error": False,
        "latency_ms": 1.0,
        "failure_categories": [] if success else ["routing_mismatch"],
        "expected": {"route": "sql"},
        "predicted": {"route": "sql" if success else "rag"},
        "errors": [],
        "created_at": "2026-12-13T00:00:00Z",
    }
    record.update(overrides)
    return record


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------


class TestMemoryRunStore:
    def test_create_get_and_newest_first(self) -> None:
        store = InMemoryEvaluationRunStore()
        first = store.create_run(_run_record("a"))
        second = store.create_run(_run_record("b"))
        assert first["seq"] < second["seq"]

        assert store.get_run("a")["id"] == "a"
        assert store.get_run("missing") is None
        assert [r["id"] for r in store.list_runs()] == ["b", "a"]
        assert store.count_runs() == 2
        assert [r["id"] for r in store.list_runs(limit=1, offset=1)] == ["a"]

    def test_status_and_department_filters(self) -> None:
        store = InMemoryEvaluationRunStore()
        store.create_run(_run_record("a", status="completed", department_id="d1"))
        store.create_run(_run_record("b", status="running", department_id="d2"))
        store.create_run(_run_record("c", status="completed", department_id=None))

        assert [r["id"] for r in store.list_runs(status="completed")] == ["c", "a"]
        assert store.count_runs(status="running") == 1
        assert [r["id"] for r in store.list_runs(
            department_id="d1", department_scoped=True,
        )] == ["a"]
        assert [r["id"] for r in store.list_runs(
            department_id=None, department_scoped=True,
        )] == ["c"]

    def test_update_run_merges_fields(self) -> None:
        store = InMemoryEvaluationRunStore()
        store.create_run(_run_record("a"))
        updated = store.update_run(
            "a", status="running", completed_tasks=3, total_tasks=10,
        )
        assert updated["status"] == "running"
        assert updated["completed_tasks"] == 3
        assert updated["total_tasks"] == 10
        assert store.update_run("missing", status="failed") is None

    def test_cases_are_ordered_and_filterable(self) -> None:
        store = InMemoryEvaluationRunStore()
        store.create_run(_run_record("a"))
        store.create_run(_run_record("b"))
        store.add_cases("a", [
            _case(2),
            _case(1, success=False),
            _case(3, success=False),
        ])
        store.add_cases("b", [_case(1)])

        assert [c["case_index"] for c in store.list_cases("a")] == [1, 2, 3]
        assert store.count_cases("a") == 3
        assert store.count_cases("a", failed_only=True) == 2
        assert [c["case_index"] for c in store.list_cases(
            "a", failed_only=True,
        )] == [1, 3]
        assert store.count_cases("b") == 1

    def test_prune_keeps_newest_runs_and_cases(self) -> None:
        store = InMemoryEvaluationRunStore()
        for index in range(4):
            store.create_run(_run_record(f"r{index}"))
            store.add_cases(f"r{index}", [_case(1)])
        store.prune(2)

        assert [r["id"] for r in store.list_runs()] == ["r3", "r2"]
        assert store.count_cases("r0") == 0
        assert store.count_cases("r3") == 1


# ---------------------------------------------------------------------------
# Executor
# ---------------------------------------------------------------------------


def _write_tasks(path: Path, tasks: list[dict]) -> Path:
    path.write_text(
        "\n".join(json.dumps(task, ensure_ascii=False) for task in tasks) + "\n",
        encoding="utf-8",
    )
    return path


def _task(task_id: str, *, expected_route: str = "sql") -> dict:
    return {
        "id": task_id,
        "question": f"question {task_id}",
        "task_type": "sql",
        "difficulty": "easy",
        "expected_route": expected_route,
        "expected_tools": [expected_route],
        "expected_tool_order": [expected_route],
        "expected_clarification": False,
        "expected_answer": "42",
        "expected_evidence": [expected_route],
    }


def _correct_prediction(task: dict) -> dict:
    return {
        "route": task["expected_route"],
        "tools": task["expected_tools"],
        "order": task["expected_tool_order"],
        "answer": "42",
        "evidence": task["expected_evidence"],
        "verification": None,
        "guard": None,
        "any_error": False,
        "failure_categories": [],
        "errors": [],
        "llm_calls": 1,
        "latency_ms": {"total_ms": 1.0},
    }


class TestExecuteRun:
    def test_scores_tasks_and_persists_failure_cases(self, tmp_path: Path) -> None:
        dataset = _write_tasks(
            tmp_path / "tasks.jsonl",
            [_task("t1"), _task("t2"), _task("t3")],
        )
        store = InMemoryEvaluationRunStore()
        store.create_run(
            _run_record("run-x", dataset=str(dataset), task_limit=3),
        )

        def predictor(task: dict) -> dict:
            if task["id"] == "t2":
                raise RuntimeError("tool exploded")
            if task["id"] == "t3":
                prediction = _correct_prediction(task)
                prediction.update({"route": "rag", "tools": ["rag"]})
                return prediction
            return _correct_prediction(task)

        result = execute_run("run-x", store=store, predictor=predictor)

        assert result is not None
        assert result["status"] == "completed"
        assert result["total_tasks"] == 3
        assert result["completed_tasks"] == 3
        assert result["failed_tasks"] == 2
        assert result["started_at"] is not None
        assert result["completed_at"] is not None
        assert result["summary"]["tasks"] == 3
        assert result["summary"]["overall"]["task_success_rate"] == pytest.approx(
            1 / 3, rel=1e-3,
        )

        cases = store.list_cases("run-x")
        assert [c["case_index"] for c in cases] == [1, 2, 3]
        assert cases[0]["success"] is True
        assert cases[1]["success"] is False
        assert cases[1]["failure_categories"] == ["executor_error"]
        assert cases[1]["any_error"] is True
        assert store.count_cases("run-x", failed_only=True) == 2

    def test_progress_is_written_before_completion(self, tmp_path: Path) -> None:
        dataset = _write_tasks(tmp_path / "tasks.jsonl", [_task(f"t{i}") for i in range(6)])
        store = InMemoryEvaluationRunStore()
        store.create_run(_run_record("run-p", dataset=str(dataset), task_limit=6))

        observed: list[int] = []

        def predictor(task: dict) -> dict:
            run = store.get_run("run-p")
            observed.append(int(run["completed_tasks"]))
            return _correct_prediction(task)

        execute_run("run-p", store=store, predictor=predictor)

        # The first task sees 0 completed, later tasks see earlier progress.
        assert observed[0] == 0
        assert max(observed) >= 5
        assert store.get_run("run-p")["completed_tasks"] == 6

    def test_missing_dataset_fails_the_run(self, tmp_path: Path) -> None:
        store = InMemoryEvaluationRunStore()
        store.create_run(
            _run_record("run-missing", dataset=str(tmp_path / "nope.jsonl")),
        )

        result = execute_run("run-missing", store=store, predictor=lambda t: {})

        assert result is not None
        assert result["status"] == "failed"
        assert "dataset could not be loaded" in (result["error"] or "")

    def test_empty_dataset_fails_the_run(self, tmp_path: Path) -> None:
        dataset = _write_tasks(tmp_path / "empty.jsonl", [])
        store = InMemoryEvaluationRunStore()
        store.create_run(_run_record("run-empty", dataset=str(dataset)))

        result = execute_run("run-empty", store=store, predictor=lambda t: {})

        assert result is not None
        assert result["status"] == "failed"
        assert "no tasks" in (result["error"] or "")


# ---------------------------------------------------------------------------
# API
# ---------------------------------------------------------------------------


@pytest.fixture()
def client(monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
    monkeypatch.setenv("EAE_AUTH_MODE", "off")
    monkeypatch.setenv("EVALUATION_STORE_BACKEND", "memory")
    monkeypatch.setenv("EVAL_RUN_DEFAULT_LIMIT", "5")
    monkeypatch.setenv("EVAL_RUN_MAX_LIMIT", "50")
    import src.api.main as main

    monkeypatch.setattr(main, "_create_employee", lambda: object())
    reset_run_store()
    try:
        yield TestClient(main.create_app())
    finally:
        reset_run_store()


@pytest.fixture()
def submitted(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    run_ids: list[str] = []
    monkeypatch.setattr(run_executor, "submit_run", run_ids.append)
    return run_ids


class TestEvaluationRunsApi:
    def test_create_run_queues_without_blocking(
        self, client: TestClient, submitted: list[str],
    ) -> None:
        response = client.post(
            "/api/evaluation/runs",
            json={"system": "B1_llm_only", "limit": 3, "offline": True},
        )
        assert response.status_code == 201
        body = response.json()
        assert body["status"] == "queued"
        assert body["system"] == "B1_llm_only"
        assert body["kind"] == "baseline"
        assert body["task_limit"] == 3
        assert body["progress"] == 0.0
        assert submitted == [body["id"]]

    def test_create_uses_defaults_and_clamps_the_limit(
        self, client: TestClient, submitted: list[str],
    ) -> None:
        default = client.post("/api/evaluation/runs", json={}).json()
        assert default["system"] == "A_full"
        assert default["task_limit"] == 5

        clamped = client.post(
            "/api/evaluation/runs", json={"limit": 10_000},
        ).json()
        assert clamped["task_limit"] == 50

    def test_unknown_system_is_rejected(
        self, client: TestClient, submitted: list[str],
    ) -> None:
        response = client.post(
            "/api/evaluation/runs", json={"system": "does-not-exist"},
        )
        assert response.status_code == 400
        assert submitted == []

    def test_list_detail_and_cases(
        self, client: TestClient, submitted: list[str],
    ) -> None:
        from src.evaluation.run_store import get_run_store

        run_id = client.post(
            "/api/evaluation/runs", json={"limit": 2},
        ).json()["id"]
        store = get_run_store()
        store.add_cases(run_id, [
            _case(1),
            _case(2, success=False, any_error=True),
        ])
        store.update_run(
            run_id,
            status="completed",
            total_tasks=2,
            completed_tasks=2,
            failed_tasks=1,
        )

        listing = client.get("/api/evaluation/runs")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1
        assert listing.json()["items"][0]["progress"] == 1.0
        assert listing.headers["x-total-count"] == "1"

        detail = client.get(f"/api/evaluation/runs/{run_id}")
        assert detail.status_code == 200
        assert detail.json()["failure_count"] == 1
        assert detail.json()["failures"][0]["task_id"] == "t2"

        cases = client.get(
            f"/api/evaluation/runs/{run_id}/cases",
            params={"failed_only": "true"},
        )
        assert cases.status_code == 200
        assert cases.json()["total"] == 1
        assert cases.json()["failed_only"] is True

    def test_missing_run_returns_404(
        self, client: TestClient, submitted: list[str],
    ) -> None:
        assert client.get("/api/evaluation/runs/nope").status_code == 404
        assert client.get("/api/evaluation/runs/nope/cases").status_code == 404

    def test_systems_endpoint_lists_phase5_systems(
        self, client: TestClient, submitted: list[str],
    ) -> None:
        response = client.get("/api/evaluation/systems")
        assert response.status_code == 200
        names = {item["name"] for item in response.json()}
        assert {"A_full", "B1_llm_only", "B2_static_rag"} <= names

    def test_summary_contract_is_unchanged(
        self, client: TestClient, submitted: list[str],
    ) -> None:
        body = client.get("/api/evaluation/summary").json()
        assert set(body) == {
            "baselines", "ablations", "verification", "available",
            "report_path", "report_excerpt",
        }
