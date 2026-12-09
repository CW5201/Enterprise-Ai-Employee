"""Calendar MCP adapter (Phase 2.3).

Available only when a calendar HTTP endpoint is configured.  Unconfigured
deployments get a structured ``unavailable`` response; nothing is fabricated.
Creating an event is a side effect, so ``create_event`` is raised to ``high``
risk via ``tool_overrides`` in ``config/settings.yaml``.

Expected provider contract (base URL from ``EAE_MCP_CALENDAR_URL``):

- ``GET  {base}/events?start=<iso>&end=<iso>`` → list of events
- ``POST {base}/events`` with ``{title, start, end, description}`` → one event

Configuration (environment of the server process):

- ``EAE_MCP_CALENDAR_URL`` — base URL of the calendar API (required).
- ``EAE_MCP_CALENDAR_TOKEN`` — optional bearer token.
- ``EAE_MCP_CALENDAR_TIMEOUT`` — default ``15`` seconds.
"""

from __future__ import annotations

import os
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP

from src.mcp.servers.common import available, unavailable

mcp = FastMCP("eae-calendar")

_COMPONENT = "calendar"
_UNCONFIGURED = "set EAE_MCP_CALENDAR_URL to enable the calendar adapter"


def _base_url() -> str:
    return os.environ.get("EAE_MCP_CALENDAR_URL", "").strip().rstrip("/")


def _token() -> str:
    return os.environ.get("EAE_MCP_CALENDAR_TOKEN", "").strip()


def _timeout() -> float:
    raw = os.environ.get("EAE_MCP_CALENDAR_TIMEOUT", "15").strip()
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
        raise RuntimeError("EAE_MCP_CALENDAR_URL is not configured")
    url = f"{base}/{path.lstrip('/')}"
    with httpx.Client(timeout=_timeout(), headers=_headers()) as client:
        response = client.request(method, url, **kwargs)
        response.raise_for_status()
        if not response.content:
            return {}
        return response.json()


def event_payload(
    title: str,
    start: str,
    end: str,
    description: str = "",
) -> dict[str, Any]:
    """Validate / normalise an event before calling the provider."""
    name = (title or "").strip()
    starts = (start or "").strip()
    ends = (end or "").strip()
    if not name:
        raise ValueError("`title` must be non-empty")
    if not starts or not ends:
        raise ValueError("`start` and `end` must be ISO-8601 timestamps")
    return {
        "title": name,
        "start": starts,
        "end": ends,
        "description": (description or "").strip(),
    }


@mcp.tool()
def calendar_status() -> dict:
    """Report whether a calendar endpoint is configured."""
    base = _base_url()
    if not base:
        return unavailable(_COMPONENT, _UNCONFIGURED)
    return available(_COMPONENT, base_url=base, authenticated=bool(_token()))


@mcp.tool()
def list_events(
    start: str | None = None,
    end: str | None = None,
) -> dict:
    """List events, optionally bounded by ISO-8601 ``start`` / ``end``."""
    if not _base_url():
        return unavailable(_COMPONENT, _UNCONFIGURED)
    params: dict[str, str] = {}
    if start:
        params["start"] = start
    if end:
        params["end"] = end
    payload = _request("GET", "/events", params=params)
    return {"available": True, "events": payload}


@mcp.tool()
def create_event(
    title: str,
    start: str,
    end: str,
    description: str = "",
) -> dict:
    """Create one calendar event (high risk; admin-only until approvals)."""
    if not _base_url():
        return unavailable(_COMPONENT, _UNCONFIGURED)
    payload = event_payload(title, start, end, description)
    created = _request("POST", "/events", json=payload)
    return {"available": True, "status": "created", "event": created}


if __name__ == "__main__":
    mcp.run(transport="stdio")
