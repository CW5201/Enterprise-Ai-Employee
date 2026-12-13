"""API route: tasks - task submission and history.

Phase 6.2: in-memory task store (no new DB dependency).

Phase 6.7: the store is written by *both* entry points.  ``POST /api/tasks``
(a blocking run) and ``POST /api/chat/stream`` (the workbench's default mode)
each record the run, so 任务历史 reflects what the user actually did — before
this, streamed runs were invisible there while their reports existed
(FH-TASK-001).
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel

from src.auth.dependencies import CurrentUser, require_permission
from src.auth.scope import DataScope, department_for_write
from src.core.pii_redaction import redact_text

logger = logging.getLogger("eae.api.tasks")

router = APIRouter(tags=["tasks"])

# In-memory task store.  FastAPI sync handlers run in a thread pool,
# so a plain dict is safe under CPython GIL.  Capped (oldest evicted first)
# so a long-lived workbench process cannot grow without bound.
_tasks: dict[str, dict[str, Any]] = {}
_tasks_seq = 0
MAX_TASKS = 200


class TaskOut(BaseModel):
    id: str
    question: str
    status: str
    created_at: str
    completed_at: str | None = None
    latency_ms: float | None = None
    route: str = ""
    answer: str = ""


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def _next_seq() -> int:
    """Monotonic ordering key.

    ``created_at`` has one-second resolution, so two runs in the same second
    would order non-deterministically; the counter keeps "newest first" true.
    """
    global _tasks_seq
    _tasks_seq += 1
    return _tasks_seq


def _to_out(record: dict[str, Any]) -> TaskOut:
    """Project a stored record onto the response model (drops ``seq``).

    Phase 6.3: legacy rows (or rows written before the policy changed) are
    still masked on read.
    """
    return TaskOut(
        id=record["id"],
        question=redact_text(record["question"]),
        status=record["status"],
        created_at=record["created_at"],
        completed_at=record.get("completed_at"),
        latency_ms=record.get("latency_ms"),
        route=record.get("route", ""),
        answer=redact_text(record.get("answer", "")),
    )


def _evict_oldest() -> None:
    if len(_tasks) > MAX_TASKS:
        oldest = min(_tasks.values(), key=lambda t: t["seq"])
        _tasks.pop(oldest["id"], None)


def _task_repository():
    """Return the optional PostgreSQL task repository (Phase 1.2)."""
    from src.db.repositories import get_task_repository

    return get_task_repository()


def _mirror_task(record: dict[str, Any]) -> None:
    """Dual-write one task record; persistence failures never break the API."""
    repo = _task_repository()
    if repo is None:
        return
    try:
        repo.upsert(record)
        repo.prune(MAX_TASKS)
    except Exception:  # noqa: BLE001 - memory store remains authoritative
        logger.warning(
            "task %s could not be mirrored to PostgreSQL",
            record.get("id"),
            exc_info=True,
        )


def record_task(
    *,
    question: str,
    status: str,
    route: str = "",
    answer: str = "",
    latency_ms: float | None = None,
    task_id: str | None = None,
    department_id: str | None = None,
) -> TaskOut:
    """Store one finished run in the task history.

    Called by POST /api/tasks (via :func:`create_task`) and by the SSE route.
    """
    record: dict[str, Any] = {
        "id": task_id or str(uuid.uuid4()),
        "seq": _next_seq(),
        "department_id": department_id,
        "question": redact_text(question),
        "status": status,
        "created_at": _now_iso(),
        "completed_at": _now_iso(),
        "latency_ms": latency_ms,
        "route": route,
        "answer": redact_text(answer),
    }
    _tasks[record["id"]] = record
    _evict_oldest()
    _mirror_task(record)
    return _to_out(record)


def task_status_for_run(*, status: str, answer: str) -> str:
    """Task-history status for one finished pipeline run.

    A run that produced an answer is ``completed`` (the same predicate the
    report store uses); a clarification reply keeps its own label so the
    history does not misreport it as a failure; everything else is ``failed``.
    """
    from src.api.routes.reports import should_record_report

    if should_record_report(status=status, answer=answer):
        return "completed"
    if status.startswith("clarif"):
        return "clarification"
    return "failed"


@router.post(
    "/tasks",
    response_model=TaskOut,
    status_code=201,
    dependencies=[Depends(require_permission("tasks:write"))],
)
def create_task(
    body: dict[str, Any], request: Request, user: CurrentUser = None,
) -> TaskOut:
    """Submit an enterprise task, run it, store the result."""
    from src.api.routes.chat import ChatRequest
    from src.api.routes.chat import chat as _run_chat

    # ``body`` is a raw dict (not a Pydantic model), so `question` can arrive
    # as any JSON type.  `(body.get("question") or "").strip()` raises
    # AttributeError on an int/dict and FastAPI turns that into a 500 instead
    # of the 422/400 the caller expects.
    raw_question = body.get("question")
    if not isinstance(raw_question, str):
        raise HTTPException(status_code=422, detail="`question` must be a string")
    question = raw_question.strip()
    if not question:
        raise HTTPException(status_code=400, detail="`question` must be non-empty")

    task_id = str(uuid.uuid4())
    now = _now_iso()

    record: dict[str, Any] = {
        "id": task_id,
        "seq": _next_seq(),
        "department_id": department_for_write(user),
        "question": redact_text(question),
        "status": "running",
        "created_at": now,
        "completed_at": None,
        "latency_ms": None,
        "route": "",
        "answer": "",
    }
    _tasks[task_id] = record
    _evict_oldest()
    _mirror_task(record)

    try:
        # Keep the two-argument call shape for anonymous / legacy callers: a
        # number of tests and integrations monkeypatch ``chat`` with a simple
        # ``(request, body)`` lambda.  Authenticated callers additionally pass
        # the resolved user so the run is stamped with its department.
        if user is None:
            result = _run_chat(
                request, ChatRequest(message=question, request_id=task_id),
            )
        else:
            result = _run_chat(
                request,
                ChatRequest(message=question, request_id=task_id),
                user=user,
            )
    except Exception:  # noqa: BLE001
        # chat() records the finished run itself via record_task(); this
        # fallback only covers a crash that happened before that point.
        logger.exception("task %s crashed before it could be recorded", task_id)
        record["status"] = "failed"
        record["completed_at"] = _now_iso()
    else:
        # chat() normally records the run under the same task_id, which
        # REPLACES the pre-created dict above with a new one carrying the real
        # status / answer / latency.  Writing onto the local `record` after
        # that would land on an orphaned object, so the store wins whenever it
        # has been written (a clarification run would otherwise be reported to
        # the client as "completed" while the history says "clarification").
        if _tasks.get(task_id) is record:
            record["status"] = "completed"
            record["route"] = result.get("route", "")
            record["answer"] = redact_text(result.get("answer", ""))
            record["latency_ms"] = result.get("latency", {}).get("total_ms", 0.0)
            record["completed_at"] = _now_iso()

    final = _tasks.get(task_id) or record
    final["completed_at"] = final.get("completed_at") or _now_iso()
    _mirror_task(final)
    return _to_out(final)


@router.get(
    "/tasks",
    response_model=list[TaskOut],
    dependencies=[Depends(require_permission("tasks:read"))],
)
def list_tasks(
    response: Response,
    limit: int | None = Query(default=None, ge=1, le=MAX_TASKS),
    offset: int = Query(default=0, ge=0),
    status: str | None = Query(default=None),
    route: str | None = Query(default=None),
    user: CurrentUser = None,
) -> list[TaskOut]:
    """Return submitted tasks, newest first.

    Optional ``limit`` / ``offset`` / ``status`` / ``route`` narrow the
    result without changing the default response: with no parameters this is
    still the full, newest-first list.  ``X-Total-Count`` reports the number
    of rows matching the filters (before pagination).

    With the PostgreSQL backend enabled, reads prefer the database (so the
    history survives a restart) and fall back to the in-memory store if the
    database is unavailable.

    Authenticated non-admin callers only see their own department
    (Phase 1.8); anonymous legacy callers and administrators see everything.
    """
    scope = DataScope.for_user(user)
    repo = _task_repository()
    if repo is not None:
        try:
            total = repo.count(
                status=status, route=route,
                department_id=scope.department_id,
                department_scoped=scope.isolated,
            )
            records = repo.list(
                limit=limit, offset=offset, status=status, route=route,
                department_id=scope.department_id,
                department_scoped=scope.isolated,
            )
            response.headers["X-Total-Count"] = str(total)
            return [_to_out(record) for record in records]
        except Exception:  # noqa: BLE001 - degrade to memory, never 500
            logger.warning(
                "task history could not be read from PostgreSQL; "
                "falling back to the in-memory store",
                exc_info=True,
            )

    items = sorted(_tasks.values(), key=lambda t: t["seq"], reverse=True)
    if status:
        items = [t for t in items if t.get("status") == status]
    if route:
        items = [t for t in items if t.get("route") == route]
    items = [t for t in items if scope.allows(t)]
    response.headers["X-Total-Count"] = str(len(items))
    window = items[offset:]
    if limit is not None:
        window = window[:limit]
    return [_to_out(t) for t in window]


@router.get(
    "/tasks/{task_id}",
    response_model=TaskOut,
    dependencies=[Depends(require_permission("tasks:read"))],
)
def get_task(task_id: str, user: CurrentUser = None) -> TaskOut:
    """Return one task by id; cross-department access is denied."""
    scope = DataScope.for_user(user)
    record: dict[str, Any] | None = None
    repo = _task_repository()
    if repo is not None:
        try:
            record = repo.get(task_id)
        except Exception:  # noqa: BLE001 - degrade to memory, never 500
            logger.warning(
                "task %s could not be read from PostgreSQL; "
                "falling back to the in-memory store",
                task_id,
                exc_info=True,
            )
    if record is None:
        record = _tasks.get(task_id)
    if record is None:
        raise HTTPException(status_code=404, detail=f"task {task_id} not found")
    if not scope.allows(record):
        raise HTTPException(
            status_code=403, detail="task belongs to another department",
        )
    return _to_out(record)


__all__ = ["MAX_TASKS", "TaskOut", "record_task", "router", "task_status_for_run"]
