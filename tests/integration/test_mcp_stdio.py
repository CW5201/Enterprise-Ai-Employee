"""Phase 2.1 real stdio MCP integration test.

Spawns a real ``mcp`` FastMCP server over stdio and drives it through the
official SDK adapter.  Opt in with::

    $env:MCP_INTEGRATION='1'
    python -m pytest tests/integration/test_mcp_stdio.py -q
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from src.core.config_loader import MCPServerSettings, MCPSettings
from src.mcp.registry import MCPToolCenter

if os.environ.get("MCP_INTEGRATION") != "1":
    pytest.skip(
        "set MCP_INTEGRATION=1 to spawn the local stdio MCP server",
        allow_module_level=True,
    )

_ROOT = Path(__file__).resolve().parents[2]
_SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_echo_server.py"


def _settings() -> MCPSettings:
    server = MCPServerSettings(
        name="echo",
        transport="stdio",
        command=sys.executable,
        args=[str(_SERVER)],
        cwd=str(_ROOT),
        env={"PYTHONPATH": str(_ROOT)},
        timeout_seconds=30,
        risk_level="low",
        permissions=[],
    )
    return MCPSettings(enabled=True, servers=[server])


@pytest.mark.integration
class TestStdioMCP:
    def test_discovery_and_two_calls(self) -> None:
        center = MCPToolCenter(_settings())

        statuses = center.servers(refresh=True)
        assert statuses[0].reachable is True, statuses[0].error
        assert statuses[0].tool_count >= 2

        tools = center.tools(refresh=True)
        names = {tool.name for tool in tools}
        assert {"echo", "add"} <= names

        echoed = center.call(
            "echo", "echo", {"text": "hello"}, user={"username": "tester"},
        )
        assert echoed.ok is True, echoed.error
        assert any("hello" in chunk for chunk in echoed.data["content"])

        added = center.call(
            "echo", "add", {"a": 2, "b": 3}, user={"username": "tester"},
        )
        assert added.ok is True, added.error
        assert added.data["structured"] in (5, {"result": 5})

        assert [record["ok"] for record in center.audit_log] == [True, True]
