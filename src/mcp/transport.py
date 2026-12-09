"""MCP transport adapters (Phase 2.1).

The registry depends on the small synchronous :class:`ToolBackend` protocol,
not on the official SDK directly.  :class:`SDKToolBackend` is the production
implementation: it opens a short-lived stdio or Streamable-HTTP session with
``mcp==1.30.0``, runs one operation, and closes it.  Tests inject a fake
backend so discovery / retry / circuit-breaker logic stays hermetic.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import logging
import os
from datetime import timedelta
from typing import Any, Protocol

from src.core.config_loader import MCPServerSettings
from src.mcp.errors import MCPBackendError

logger = logging.getLogger("eae.mcp.transport")

__all__ = ["SDKToolBackend", "ToolBackend", "run_sync"]


class ToolBackend(Protocol):
    """Transport-level operations the tool center needs."""

    def list_tools(self, server: MCPServerSettings) -> list[dict[str, Any]]: ...

    def call_tool(
        self,
        server: MCPServerSettings,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]: ...

    def ping(self, server: MCPServerSettings) -> bool: ...


def run_sync(coro: Any) -> Any:
    """Run a coroutine to completion from synchronous code.

    FastAPI runs ``def`` routes in a worker thread (no running loop), so
    ``asyncio.run`` is the normal path.  If a caller already owns a loop we
    run the coroutine on a private thread to avoid ``RuntimeError``.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class SDKToolBackend:
    """Official ``mcp`` SDK adapter (stdio + Streamable HTTP)."""

    def list_tools(self, server: MCPServerSettings) -> list[dict[str, Any]]:
        return run_sync(self._alist(server))

    def call_tool(
        self,
        server: MCPServerSettings,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        return run_sync(self._acall(server, name, arguments))

    def ping(self, server: MCPServerSettings) -> bool:
        return run_sync(self._aping(server))

    # -- async internals ----------------------------------------------------

    async def _alist(self, server: MCPServerSettings) -> list[dict[str, Any]]:
        async def action(session: Any) -> list[dict[str, Any]]:
            result = await session.list_tools()
            return [_tool_to_dict(tool) for tool in (result.tools or [])]

        return await self._with_session(server, action)

    async def _acall(
        self,
        server: MCPServerSettings,
        name: str,
        arguments: dict[str, Any],
    ) -> dict[str, Any]:
        async def action(session: Any) -> dict[str, Any]:
            result = await session.call_tool(name, arguments=arguments)
            return _call_to_dict(result)

        return await self._with_session(server, action)

    async def _aping(self, server: MCPServerSettings) -> bool:
        async def action(session: Any) -> bool:
            await session.send_ping()
            return True

        return await self._with_session(server, action)

    async def _with_session(self, server: MCPServerSettings, action: Any) -> Any:
        try:
            return await self._open(server, action)
        except MCPBackendError:
            raise
        except Exception as exc:  # noqa: BLE001 - transport boundary
            raise MCPBackendError(
                f"MCP server {server.name!r} failed: {type(exc).__name__}",
                details={"server": server.name, "error": _safe_text(str(exc))},
            ) from exc

    async def _open(self, server: MCPServerSettings, action: Any) -> Any:
        if server.transport == "stdio":
            from mcp.client.stdio import stdio_client

            from mcp import StdioServerParameters

            env = None
            if server.env:
                env = {**os.environ, **server.env}
            params = StdioServerParameters(
                command=server.command,
                args=list(server.args) or [],
                env=env,
                cwd=server.cwd or None,
            )
            async with (
                stdio_client(params) as (read, write),
                self._client_session(read, write, server) as session,
            ):
                await session.initialize()
                return await action(session)

        if server.transport == "http":
            try:
                from mcp.client.streamable_http import streamable_http_client
            except ImportError:  # pragma: no cover - older SDK spellings
                from mcp.client.streamable_http import (
                    streamablehttp_client as streamable_http_client,
                )

            async with (
                streamable_http_client(server.url) as (read, write, _sid),
                self._client_session(read, write, server) as session,
            ):
                await session.initialize()
                return await action(session)

        raise MCPBackendError(
            f"unsupported MCP transport {server.transport!r}",
            details={"server": server.name, "transport": server.transport},
        )

    def _client_session(self, read: Any, write: Any, server: MCPServerSettings) -> Any:
        from mcp import ClientSession

        timeout = None
        if server.timeout_seconds > 0:
            timeout = timedelta(seconds=server.timeout_seconds)
        return ClientSession(read, write, read_timeout_seconds=timeout)


def _tool_to_dict(tool: Any) -> dict[str, Any]:
    return {
        "name": str(getattr(tool, "name", "") or ""),
        "description": str(getattr(tool, "description", "") or ""),
        "input_schema": getattr(tool, "inputSchema", None) or {},
    }


def _call_to_dict(result: Any) -> dict[str, Any]:
    texts: list[str] = []
    for block in getattr(result, "content", None) or []:
        if getattr(block, "type", None) == "text":
            texts.append(str(getattr(block, "text", "") or ""))
    return {
        "is_error": bool(getattr(result, "isError", False)),
        "content": texts,
        "structured": getattr(result, "structuredContent", None),
        "meta": getattr(result, "meta", None),
    }


def _safe_text(text: str, limit: int = 300) -> str:
    return text.replace("\n", " ")[:limit]
