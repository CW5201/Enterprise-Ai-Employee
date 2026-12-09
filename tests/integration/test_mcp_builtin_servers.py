"""Phase 2.2 real stdio integration tests for the built-in MCP servers.

Opt in with::

    $env:MCP_INTEGRATION='1'
    python -m pytest tests/integration/test_mcp_builtin_servers.py -q
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import duckdb
import pytest

from src.core.config_loader import MCPServerSettings, MCPSettings
from src.mcp.models import MCPCallResult
from src.mcp.registry import MCPToolCenter

if os.environ.get("MCP_INTEGRATION") != "1":
    pytest.skip(
        "set MCP_INTEGRATION=1 to spawn the built-in stdio MCP servers",
        allow_module_level=True,
    )

_ROOT = Path(__file__).resolve().parents[2]
_USER = {"username": "tester"}


def _center(module: str, env: dict[str, str]) -> MCPToolCenter:
    server = MCPServerSettings(
        name=module.rsplit(".", 1)[-1],
        transport="stdio",
        command=sys.executable,
        args=["-m", module],
        cwd=str(_ROOT),
        env={"PYTHONPATH": str(_ROOT), **env},
        timeout_seconds=30,
    )
    return MCPToolCenter(MCPSettings(enabled=True, servers=[server]))


def _structured(result: MCPCallResult) -> Any:
    data = result.data or {}
    structured = data.get("structured")
    if isinstance(structured, dict) and set(structured) == {"result"}:
        return structured["result"]
    if structured is not None:
        return structured
    content = data.get("content") or []
    if content:
        try:
            return json.loads(content[0])
        except (TypeError, ValueError):
            return content[0]
    return None


@pytest.mark.integration
class TestFilesystemServer:
    def test_list_and_read_inside_sandbox(self, tmp_path: Path) -> None:
        (tmp_path / "notes.txt").write_text("hello sandbox", encoding="utf-8")
        sub = tmp_path / "sub"
        sub.mkdir()
        (sub / "a.txt").write_text("A", encoding="utf-8")

        center = _center(
            "src.mcp.servers.filesystem", {"EAE_MCP_FS_ROOT": str(tmp_path)},
        )
        names = {tool.name for tool in center.tools(refresh=True)}
        assert {"list_files", "read_text", "stat", "sandbox_info"} <= names

        listed = center.call("filesystem", "list_files", {"path": "."}, user=_USER)
        assert listed.ok is True, listed.error
        assert "notes.txt" in _structured(listed)

        read = center.call(
            "filesystem", "read_text", {"path": "notes.txt"}, user=_USER,
        )
        assert read.ok is True, read.error
        assert _structured(read) == "hello sandbox"

    def test_traversal_is_rejected(self, tmp_path: Path) -> None:
        root = tmp_path / "root"
        root.mkdir()
        (tmp_path / "outside.txt").write_text("secret", encoding="utf-8")

        center = _center(
            "src.mcp.servers.filesystem", {"EAE_MCP_FS_ROOT": str(root)},
        )
        escaped = center.call(
            "filesystem", "read_text", {"path": "../outside.txt"}, user=_USER,
        )
        assert escaped.ok is False
        assert escaped.error


@pytest.mark.integration
class TestDatabaseServer:
    def test_list_and_query_and_reject_write(self, tmp_path: Path) -> None:
        db_path = tmp_path / "mcp_test.duckdb"
        connection = duckdb.connect(str(db_path))
        connection.execute(
            "CREATE TABLE sales (region VARCHAR, amount INTEGER)"
        )
        connection.execute(
            "INSERT INTO sales VALUES ('north', 10), ('north', 5), ('south', 7)"
        )
        connection.close()

        center = _center(
            "src.mcp.servers.database", {"EAE_MCP_DUCKDB_PATH": str(db_path)},
        )
        tables = center.call("database", "list_tables", {}, user=_USER)
        assert tables.ok is True, tables.error
        assert "sales" in _structured(tables)

        queried = center.call(
            "database",
            "query",
            {
                "sql": (
                    "SELECT region, SUM(amount) AS total FROM sales "
                    "GROUP BY region ORDER BY region"
                )
            },
            user=_USER,
        )
        assert queried.ok is True, queried.error
        payload = _structured(queried)
        assert payload["columns"] == ["region", "total"]
        assert payload["row_count"] == 2

        rejected = center.call(
            "database", "query", {"sql": "DELETE FROM sales"}, user=_USER,
        )
        assert rejected.ok is False
        assert rejected.error
