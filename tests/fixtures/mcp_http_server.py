"""Streamable-HTTP MCP fixture server used by ``test_mcp_http.py``.

The port is passed through ``MCP_HTTP_PORT``; run standalone with::

    $env:MCP_HTTP_PORT='8765'
    python tests/fixtures/mcp_http_server.py
"""

from __future__ import annotations

import os

from mcp.server.fastmcp import FastMCP

mcp = FastMCP(
    "eae-http",
    host="127.0.0.1",
    port=int(os.environ.get("MCP_HTTP_PORT", "8765")),
)


@mcp.tool()
def ping() -> str:
    """Return ``pong``."""
    return "pong"


@mcp.tool()
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
