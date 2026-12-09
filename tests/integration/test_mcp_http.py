"""Phase 2.3 real Streamable-HTTP MCP integration test.

Spawns a real FastMCP server over HTTP (not stdio) and drives it through the
official SDK adapter, closing the Phase 2.1 gap where HTTP was implemented but
not exercised against a live server.

Opt in with::

    $env:MCP_INTEGRATION='1'
    python -m pytest tests/integration/test_mcp_http.py -q
"""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from src.core.config_loader import MCPServerSettings, MCPSettings
from src.mcp.registry import MCPToolCenter

if os.environ.get("MCP_INTEGRATION") != "1":
    pytest.skip(
        "set MCP_INTEGRATION=1 to spawn the Streamable-HTTP MCP server",
        allow_module_level=True,
    )

_ROOT = Path(__file__).resolve().parents[2]
_SERVER = Path(__file__).resolve().parents[1] / "fixtures" / "mcp_http_server.py"


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _wait_for_port(port: int, timeout: float = 30.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.2)
    raise AssertionError(f"MCP HTTP server did not listen on port {port}")


def _wait_for_tools(center: MCPToolCenter, timeout: float = 20.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if center.tools(refresh=True):
            return
        time.sleep(0.25)
    raise AssertionError("MCP HTTP server did not advertise any tools")


@pytest.mark.integration
class TestStreamableHttpMCP:
    def test_discovery_and_call_over_http(self) -> None:
        port = _free_port()
        env = {
            **os.environ,
            "PYTHONPATH": str(_ROOT),
            "MCP_HTTP_PORT": str(port),
        }
        process = subprocess.Popen(
            [sys.executable, str(_SERVER)],
            cwd=str(_ROOT),
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            _wait_for_port(port)
            server = MCPServerSettings(
                name="http",
                transport="http",
                url=f"http://127.0.0.1:{port}/mcp",
                timeout_seconds=30,
            )
            center = MCPToolCenter(MCPSettings(enabled=True, servers=[server]))
            _wait_for_tools(center)

            tools = {tool.name for tool in center.tools(refresh=True)}
            assert {"ping", "add"} <= tools

            statuses = center.servers(refresh=True)
            assert statuses[0].reachable is True, statuses[0].error
            assert statuses[0].transport == "http"

            pinged = center.call(
                "http", "ping", {}, user={"username": "tester"},
            )
            assert pinged.ok is True, pinged.error
            assert "pong" in pinged.data["content"]

            added = center.call(
                "http", "add", {"a": 20, "b": 22}, user={"username": "tester"},
            )
            assert added.ok is True, added.error
            assert added.data["structured"] in (42, {"result": 42})
        finally:
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=10)
