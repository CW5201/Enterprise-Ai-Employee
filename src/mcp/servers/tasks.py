"""Task-management MCP adapter (Phase 2.3).

Thin client over the existing Task API, never a second writer: every read or
create goes through the HTTP API, so authentication, RBAC and department
isolation keep applying exactly as they do for direct callers.

Configuration (environment of the server process):

- ``EAE_MCP_TASKS_API`` — base URL including ``/api`` (e.g.
  ``http://127.0.0.1:8000/api``).  Unset → *every* tool reports
  ``unavailable`` instead of guessing a host.
- ``EAE_MCP_TASKS_TOKEN`` — optional bearer token forwarded to the API.  When
  omitted the request is anonymous, which only works while the deployment runs
  ``EAE_AUTH_MODE=off`` / ``optional``.
- ``EAE_MCP_TASKS_TIMEOUT`` — request timeout in seconds (default 15).

Writing tools are advertised like every other tool; risk is raised to ``high``
in ``config/settings.yaml`` via ``tool_overrides`` so Phase 2.1 governance
requires an admin (a real approval queue arrives in Phase 4).
"""

from __future__ import annotations

import os
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

from src.mcp.servers.common import available, unavailable

mcp = FastMCP("eae-tasks")

_COMPONENT = "tasks"


def _base_url() -> str:
    return os.environ.get("EAE_MCP_TASKS_API", "").strip().rstrip("/")


def _token() -> str:
    return os.environ.get("EAE_MCP_TASKS_TOKEN", "").strip()


def _timeout() -> float:
    raw = os.environ.get("EAE_MCP_TASKS_TIMEOUT", "15").strip()
    try:
        return max(1.0, float(raw))
    except ValueError:
        return 15.0


def _headers() -> dict[str, str]:
    token = _token()
    if token:
        return {"Authorization": f"Bearer {token}"}
    return {}


def _request(method: str, path: str, **kwargs: Any) -> Any:
    base = _base_url()
    if not base:
        raise RuntimeError("EAE_MCP_TASKS_API is not configured")
    url = f"{base}/{path.lstrip('/')}"
    with httpx.Client(timeout=_timeout(), headers=_headers()) as client:
        response = client.request(method, url, **kwargs)
        response.raise_for_status()
        if not response.content:
            return {}
        return response.json()


@mcp.tool()
def task_api_status() -> dict:
    """Report whether the task-management adapter is configured."""
    base = _base_url()
    if not base:
        return unavailable(
            _COMPONENT, "set EAE_MCP_TASKS_API to the internal Task API base URL",
        )
    return available(
        _COMPONENT, base_url=base, authenticated=bool(_token()),
    )


@mcp.tool()
def list_tasks(
    status: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """List tasks through ``GET /api/tasks`` (department-filtered by the API)."""
    if not _base_url():
        return unavailable(
            _COMPONENT, "set EAE_MCP_TASKS_API to the internal Task API base URL",
        )
    params: dict[str, Any] = {
        "limit": max(1, min(int(limit), 200)),
        "offset": max(0, int(offset)),
    }
    if status:
        params["status"] = status
    payload = _request("GET", "/tasks", params=params)
    return {"available": True, "tasks": payload}


@mcp.tool()
def get_task(task_id: str) -> dict:
    """Fetch one task through ``GET /api/tasks/{task_id}``."""
    if not _base_url():
        return unavailable(
            _COMPONENT, "set EAE_MCP_TASKS_API to the internal Task API base URL",
        )
    payload = _request("GET", f"/tasks/{task_id}")
    return {"available": True, "task": payload}


@mcp.tool()
def create_task(question: str) -> dict:
    """Submit a task through ``POST /api/tasks`` (high risk; admin-only)."""
    if not _base_url():
        return unavailable(
            _COMPONENT, "set EAE_MCP_TASKS_API to the internal Task API base URL",
        )
    text = (question or "").strip()
    if not text:
        raise ValueError("`question` must be non-empty")
    payload = _request("POST", "/tasks", json={"question": text})
    return {"available": True, "task": payload}


if __name__ == "__main__":
    mcp.run(transport="stdio")
