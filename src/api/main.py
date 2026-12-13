"""FastAPI application factory for the Enterprise AI Employee service.

Phase 6 routes:
- POST /api/chat           - one enterprise task end to end (unchanged)
- POST /api/chat/stream    - SSE streaming of pipeline progress
- GET  /health             - component health check
- POST/GET /api/tasks     - task submission and history
- GET  /api/knowledge/*   - knowledge base document listing
- GET  /api/graph/*       - Neo4j entity / relation queries
- GET  /api/reports       - report listing
- GET  /api/audit         - tool-call audit ledger
- GET  /api/evaluation/*  - evaluation summary
- GET  /api/analytics/*   - BI aggregations over DuckDB
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from src.api.rate_limit import install_rate_limit
from src.api.routes.analytics import router as analytics_router
from src.api.routes.approvals import router as approvals_router
from src.api.routes.audit import router as audit_router
from src.api.routes.auth import router as auth_router
from src.api.routes.chat import ChatRequest, ChatResponse
from src.api.routes.chat import router as chat_router
from src.api.routes.chat_stream import router as chat_stream_router
from src.api.routes.evaluation import router as evaluation_router
from src.api.routes.graph import router as graph_router
from src.api.routes.knowledge import router as knowledge_router
from src.api.routes.mcp import router as mcp_router
from src.api.routes.reports import router as reports_router
from src.api.routes.skills import router as skills_router
from src.api.routes.tasks import router as tasks_router
from src.api.routes.trace import router as trace_router
from src.api.routes.workflows import router as workflows_router
from src.auth.dependencies import require_authenticated
from src.core.exceptions import RetrievalError
from src.core.pii_redaction import install_log_redaction
from src.graph.builder import DigitalEmployee

logger = logging.getLogger("eae.api")


def _create_employee() -> DigitalEmployee:
    """Build the default employee.

    Phase 6 frontend workbench: when the formal Milvus backend is
    unreachable (no server started, no .env credentials) the service still
    boots with the in-memory fake store, so the routes and SSE stream
    remain usable.  Retrieval quality degrades to the lexical path and
    /health reports the vector backend accordingly.  This is an explicit,
    env-driven choice — a deployment that configures the formal backend
    keeps failing fast as before.
    """
    import os

    if os.environ.get("EAE_RAG_BACKEND") == "fake":
        return DigitalEmployee(backend="fake", retrieval_mode="hybrid",
                              phase3=True, phase4=True)
    try:
        return DigitalEmployee(backend="milvus", retrieval_mode="hybrid",
                               phase3=True, phase4=True)
    except RetrievalError as exc:
        logger.warning("Milvus unavailable at boot (%s); falling back to "
                       "in-memory fake store", exc)
        return DigitalEmployee(backend="fake", retrieval_mode="hybrid",
                               phase3=True, phase4=True)


def create_app() -> FastAPI:
    # Phase 6.3: one PII policy for every application log record.
    install_log_redaction()
    app = FastAPI(title="Enterprise AI Employee", version="0.6.0")
    # Phase 6.4: rate limiting is added *before* CORS so the CORS layer stays
    # outermost and still decorates a 429 with the browser-facing headers.
    install_rate_limit(app)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["POST", "GET", "OPTIONS"],
        allow_headers=["*"],
    )
    app.state.employee = _create_employee()

    # Phase 2 / 6.1
    app.include_router(
        chat_router, prefix="/api", dependencies=[Depends(require_authenticated)],
    )
    # Phase 6.2
    app.include_router(
        tasks_router, prefix="/api", dependencies=[Depends(require_authenticated)],
    )
    # Phase 6.3
    app.include_router(
        chat_stream_router, prefix="/api",
        dependencies=[Depends(require_authenticated)],
    )
    # Phase 6.5
    app.include_router(
        knowledge_router, prefix="/api",
        dependencies=[Depends(require_authenticated)],
    )
    app.include_router(
        graph_router, prefix="/api", dependencies=[Depends(require_authenticated)],
    )
    app.include_router(
        reports_router, prefix="/api",
        dependencies=[Depends(require_authenticated)],
    )
    app.include_router(
        analytics_router, prefix="/api",
        dependencies=[Depends(require_authenticated)],
    )
    # Phase 1.4
    app.include_router(
        audit_router, prefix="/api", dependencies=[Depends(require_authenticated)],
    )
    # Phase 6.6
    app.include_router(
        evaluation_router, prefix="/api",
        dependencies=[Depends(require_authenticated)],
    )
    # Phase 2.1 - MCP Tool Center (disabled by default)
    app.include_router(
        mcp_router, prefix="/api", dependencies=[Depends(require_authenticated)],
    )
    # Phase 3.3 - Enterprise Skill Center (disabled by default)
    app.include_router(
        skills_router, prefix="/api", dependencies=[Depends(require_authenticated)],
    )
    # Phase 4.1 - Human-in-the-loop approval queue
    app.include_router(
        approvals_router, prefix="/api",
        dependencies=[Depends(require_authenticated)],
    )
    # Phase 4.2 - Resumable workflows (disabled by default)
    app.include_router(
        workflows_router, prefix="/api",
        dependencies=[Depends(require_authenticated)],
    )
    # Phase 5.2 - Agent trace / model + tool observability (disabled by default)
    app.include_router(
        trace_router, prefix="/api",
        dependencies=[Depends(require_authenticated)],
    )
    # Phase 1.6 - login / refresh must stay reachable without a token.
    app.include_router(auth_router, prefix="/api")

    @app.get("/health")
    def health() -> dict[str, Any]:
        # LLM
        try:
            from src.core.llm_client import LLMClient

            llm = LLMClient()
            llm_status = "ok" if not llm.offline else "offline (no endpoint configured)"
        except Exception as exc:  # noqa: BLE001
            llm_status = f"error: {exc}"

        # Embedding
        try:
            from src.core.embedder import EmbeddingUnavailableError, create_embedder

            embedder = create_embedder()
            embedding_status = f"ok ({embedder.backend})"
        except EmbeddingUnavailableError:
            # Honest status: the local BGE-M3 model is not installed / not
            # downloadable.  The pipeline itself still works with lexical
            # retrieval; do not advertise a broken backend as an error.
            embedding_status = "offline (model not available)"

        # Milvus
        milvus_status = "not checked"
        milvus_info: dict[str, Any] = {}
        try:
            from src.core.exceptions import RetrievalError
            from src.core.vector_store import create_vector_store

            store = create_vector_store(backend="milvus")
            milvus_info = store.health_check()
            milvus_status = "ok"
        except RetrievalError as exc:
            # Distinguish "server not running" from misconfiguration so the
            # workbench dashboard can show an honest, readable status.
            # create_vector_store() always populates details["uri"] on a
            # connection failure, so that is the reliable "offline" signal.
            milvus_status = "offline" if exc.details.get("uri") else f"error: {exc}"

        # Database (DuckDB)
        db_status = "ok"
        try:
            import duckdb

            # Match the pipeline's actual data source: analytics / SQL
            # execution both read default_database_path() (data/runtime/
            # wwi.duckdb), so /health must check the same file or it
            # reports a different DB than the one BI / SQL actually use.
            from src.core.sql_executor import default_database_path

            db_path = default_database_path()
            if db_path.exists():
                conn = duckdb.connect(str(db_path), read_only=True)
                conn.close()
            else:
                db_status = "not found"
        except Exception as exc:  # noqa: BLE001
            db_status = f"error: {exc}"

        # PostgreSQL (Phase 1.1 infrastructure).  Kept separate from the
        # DuckDB "database" field so existing consumers keep their contract.
        # A disabled database returns instantly; a configured but unreachable
        # one reports offline without preventing the other checks from
        # running.  Failures never include the password.
        postgres_status = "not configured"
        postgres_info: dict[str, Any] = {}
        try:
            from src.db.database import database_health

            postgres_info = database_health()
            if postgres_info.get("ok"):
                postgres_status = "ok"
            elif not postgres_info.get("configured", True):
                postgres_status = "not configured"
            else:
                error = str(postgres_info.get("error", "unknown error"))
                postgres_status = f"offline: {error}"
        except Exception as exc:  # noqa: BLE001
            postgres_status = f"error: {exc}"

        # Report object storage (Phase 1.7).  Disabled by default, so this is a
        # no-op unless the deployment opts in.
        object_storage_status = "not configured"
        object_storage_info: dict[str, Any] = {}
        try:
            from src.storage import get_report_object_store

            store = get_report_object_store()
            if store is not None:
                object_storage_info = store.health()
                object_storage_status = (
                    "ok" if object_storage_info.get("ok") else "offline"
                )
        except Exception as exc:  # noqa: BLE001
            object_storage_status = f"error: {exc}"

        degraded = (
            "error" in milvus_status
            or postgres_status.startswith("offline:")
            or postgres_status.startswith("error:")
            or object_storage_status.startswith("offline")
            or object_storage_status.startswith("error")
        )
        return {
            "status": "degraded" if degraded else "ok",
            "llm": llm_status,
            "embedding": embedding_status,
            "milvus": milvus_status,
            "milvus_details": milvus_info,
            "database": db_status,
            "postgres": postgres_status,
            "postgres_details": postgres_info,
            "object_storage": object_storage_status,
            "object_storage_details": object_storage_info,
        }

    return app


app = create_app()

__all__ = ["app", "ChatRequest", "ChatResponse", "create_app"]
