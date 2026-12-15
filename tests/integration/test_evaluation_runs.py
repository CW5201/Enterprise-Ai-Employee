"""Phase 6.5 real-PostgreSQL tests: Evaluation Center runs and cases.

Run with a real database only::

    $env:POSTGRES_INTEGRATION='1'
    $env:POSTGRES_ENABLED='true'
    $env:POSTGRES_HOST='127.0.0.1'
    $env:POSTGRES_PORT='55432'
    $env:POSTGRES_DB='eae_test'
    $env:POSTGRES_USER='eae'
    $env:POSTGRES_PASSWORD='<local test password>'
    python -m pytest tests/integration/test_evaluation_runs.py -q

The suite refuses to touch a database whose name does not end in ``_test``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect, text

from src.core.config_loader import DatabaseSettings, get_settings
from src.db.config import build_database_url
from src.db.database import Database, reset_database
from src.evaluation.run_store import (
    PostgresEvaluationRunStore,
    reset_run_store,
)

if os.environ.get("POSTGRES_INTEGRATION") != "1":
    pytest.skip(
        "set POSTGRES_INTEGRATION=1 with a real PostgreSQL test database",
        allow_module_level=True,
    )

_PROJECT_ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def db_settings() -> DatabaseSettings:
    settings = get_settings().database
    if not settings.configured:
        pytest.fail(
            "POSTGRES_INTEGRATION=1 but PostgreSQL is not configured "
            "(POSTGRES_ENABLED/POSTGRES_* or DATABASE_URL)"
        )
    database_name = build_database_url(settings).database or ""
    if not database_name.endswith("_test"):
        pytest.fail(
            f"refusing destructive persistence tests against non-test database "
            f"{database_name!r}; use a name ending in '_test'"
        )
    return settings


@pytest.fixture()
def database(db_settings: DatabaseSettings):
    reset_database()
    db = Database(db_settings)
    try:
        yield db
    finally:
        db.dispose()
        reset_database()


@pytest.fixture()
def alembic_cfg() -> Config:
    cfg = Config(str(_PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_PROJECT_ROOT / "alembic"))
    return cfg


@pytest.fixture()
def migrated(database: Database, alembic_cfg: Config):
    command.upgrade(alembic_cfg, "head")
    with database.engine.begin() as connection:
        connection.execute(text("DELETE FROM evaluation_cases"))
        connection.execute(text("DELETE FROM evaluation_runs"))
    reset_run_store()
    return database


def _run_record(run_id: str, **overrides: object) -> dict:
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


@pytest.mark.integration
class TestEvaluationSchema:
    def test_tables_and_columns(self, migrated: Database) -> None:
        inspector = inspect(migrated.engine)
        tables = set(inspector.get_table_names())
        assert {"evaluation_runs", "evaluation_cases"} <= tables

        run_columns = {c["name"] for c in inspector.get_columns("evaluation_runs")}
        assert run_columns == {
            "id", "seq", "department_id", "system", "kind", "dataset", "status",
            "offline", "task_limit", "total_tasks", "completed_tasks",
            "failed_tasks", "summary", "error", "requested_by", "created_at",
            "started_at", "completed_at",
        }
        case_columns = {c["name"] for c in inspector.get_columns("evaluation_cases")}
        assert case_columns == {
            "id", "seq", "run_id", "case_index", "task_id", "task_type",
            "difficulty", "success", "route_correct", "tool_f1",
            "answer_exact", "any_error", "latency_ms", "failure_categories",
            "expected", "predicted", "errors", "created_at",
        }

        run_indexes = {i["name"] for i in inspector.get_indexes("evaluation_runs")}
        assert {
            "ix_evaluation_runs_department_id",
            "ix_evaluation_runs_system",
            "ix_evaluation_runs_status",
        } <= run_indexes
        case_indexes = {i["name"] for i in inspector.get_indexes("evaluation_cases")}
        assert {
            "ix_evaluation_cases_run_id",
            "ix_evaluation_cases_task_id",
        } <= case_indexes


@pytest.mark.integration
class TestPostgresEvaluationStore:
    def test_create_update_list_and_filters(self, migrated: Database) -> None:
        store = PostgresEvaluationRunStore(migrated)
        first = store.create_run(
            _run_record("r1", status="completed", department_id=None),
        )
        second = store.create_run(
            _run_record("r2", status="running", department_id=None),
        )
        assert first["seq"] < second["seq"]
        assert first["summary"] == {}

        updated = store.update_run(
            "r1",
            completed_tasks=2,
            failed_tasks=1,
            summary={"tasks": 2, "overall": {"task_success_rate": 0.5}},
            completed_at="2026-12-13T00:01:00Z",
        )
        assert updated is not None
        assert updated["completed_tasks"] == 2
        assert updated["summary"]["tasks"] == 2
        assert updated["completed_at"] == "2026-12-13T00:01:00Z"

        assert [r["id"] for r in store.list_runs()] == ["r2", "r1"]
        assert [r["id"] for r in store.list_runs(status="completed")] == ["r1"]
        assert store.count_runs() == 2
        assert store.count_runs(status="running") == 1

    def test_cases_are_ordered_filtered_and_cascade(self, migrated: Database) -> None:
        store = PostgresEvaluationRunStore(migrated)
        store.create_run(_run_record("r1"))
        store.add_cases("r1", [
            _case(2),
            _case(1, success=False),
            _case(3, success=False, any_error=True),
        ])

        cases = store.list_cases("r1")
        assert [c["case_index"] for c in cases] == [1, 2, 3]
        assert cases[0]["failure_categories"] == ["routing_mismatch"]
        assert cases[1]["expected"] == {"route": "sql"}

        assert store.count_cases("r1") == 3
        assert store.count_cases("r1", failed_only=True) == 2
        assert [c["case_index"] for c in store.list_cases(
            "r1", failed_only=True,
        )] == [1, 3]

        with migrated.engine.begin() as connection:
            connection.execute(
                text("DELETE FROM evaluation_runs WHERE id = 'r1'"),
            )
        assert store.count_cases("r1") == 0
        assert store.get_run("r1") is None

    def test_prune_keeps_the_newest_runs(self, migrated: Database) -> None:
        store = PostgresEvaluationRunStore(migrated)
        for index in range(4):
            store.create_run(_run_record(f"r{index}"))
            store.add_cases(f"r{index}", [_case(1)])
        store.prune(2)

        assert [r["id"] for r in store.list_runs()] == ["r3", "r2"]
        assert store.count_cases("r0") == 0
        assert store.count_cases("r3") == 1


@pytest.mark.integration
class TestExecutorWithPostgres:
    def test_fake_predictor_persists_progress_and_summary(
        self, migrated: Database, tmp_path: Path,
    ) -> None:
        from src.evaluation.run_executor import execute_run

        dataset = tmp_path / "tasks.jsonl"
        dataset.write_text(
            "\n".join(
                json.dumps(
                    {
                        "id": f"t{index}",
                        "question": "q",
                        "task_type": "sql",
                        "difficulty": "easy",
                        "expected_route": "sql",
                        "expected_tools": ["sql"],
                        "expected_tool_order": ["sql"],
                        "expected_clarification": False,
                        "expected_answer": "42",
                        "expected_evidence": ["sql"],
                    },
                    ensure_ascii=False,
                )
                for index in (1, 2)
            )
            + "\n",
            encoding="utf-8",
        )
        store = PostgresEvaluationRunStore(migrated)
        store.create_run(
            _run_record("run-exec", dataset=str(dataset), task_limit=2),
        )

        def predictor(task: dict) -> dict:
            return {
                "route": "sql", "tools": ["sql"], "order": ["sql"],
                "answer": "42", "evidence": ["sql"], "verification": None,
                "guard": None, "any_error": False, "failure_categories": [],
                "errors": [], "llm_calls": 1, "latency_ms": {"total_ms": 2.0},
            }

        result = execute_run("run-exec", store=store, predictor=predictor)
        assert result is not None
        assert result["status"] == "completed"
        assert result["completed_tasks"] == 2
        assert result["failed_tasks"] == 0
        assert result["summary"]["tasks"] == 2
        assert store.count_cases("run-exec") == 2
        assert store.count_cases("run-exec", failed_only=True) == 0

    def test_real_phase5_harness_smoke(self, migrated: Database) -> None:
        """Two tasks through the real (offline) B1 harness, persisted."""
        from src.evaluation.run_executor import execute_run

        store = PostgresEvaluationRunStore(migrated)
        store.create_run(
            _run_record(
                "run-real",
                system="B1_llm_only",
                kind="baseline",
                task_limit=2,
            ),
        )

        result = execute_run("run-real", store=store)
        assert result is not None
        assert result["status"] == "completed", result["error"]
        assert result["total_tasks"] == 2
        assert result["summary"]["tasks"] == 2
        assert store.count_cases("run-real") == 2


@pytest.mark.integration
class TestEvaluationApiWithPostgres:
    def test_route_uses_the_postgres_store(
        self, migrated: Database, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from fastapi.testclient import TestClient

        # Environment first: ``src.api.main`` builds the module-level app at
        # import time, and without the fake RAG backend that build loads the
        # sentence-transformers embedder (a ~500 s network timeout offline).
        monkeypatch.setenv("EAE_AUTH_MODE", "off")
        monkeypatch.setenv("EAE_RAG_BACKEND", "fake")
        monkeypatch.setenv("EVALUATION_STORE_BACKEND", "postgres")

        import src.api.main as main
        from src.evaluation import run_executor

        monkeypatch.setattr(main, "_create_employee", lambda: object())
        submitted: list[str] = []
        monkeypatch.setattr(run_executor, "submit_run", submitted.append)

        client = TestClient(main.create_app())
        created = client.post(
            "/api/evaluation/runs", json={"system": "B1_llm_only", "limit": 1},
        )
        assert created.status_code == 201
        run_id = created.json()["id"]
        assert submitted == [run_id]

        # The row really is in PostgreSQL, not the memory fallback.
        store = PostgresEvaluationRunStore(migrated)
        assert store.get_run(run_id) is not None

        listing = client.get("/api/evaluation/runs")
        assert listing.status_code == 200
        assert listing.json()["total"] == 1
        assert listing.json()["items"][0]["id"] == run_id

        detail = client.get(f"/api/evaluation/runs/{run_id}")
        assert detail.status_code == 200
        assert detail.json()["status"] == "queued"
