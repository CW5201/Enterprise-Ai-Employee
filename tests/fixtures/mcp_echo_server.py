"""Minimal stdio MCP server used by the Phase 2.1 integration test.

Run standalone with::

    python tests/fixtures/mcp_echo_server.py
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("eae-echo")


@mcp.tool()
def echo(text: str) -> str:
    """Return the input prefixed with ``echo:``."""
    return f"echo:{text}"


@mcp.tool()
def add(a: int, b: int) -> int:
    """Add two integers."""
    return a + b


if __name__ == "__main__":
    mcp.run(transport="stdio")
