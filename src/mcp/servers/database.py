"""Built-in read-only database MCP server (Phase 2.2).

Query a DuckDB file through the existing :class:`SQLExecutor` guard: exactly
one ``SELECT``/``WITH`` statement, keyword and file-function blacklists, a
statement timeout and a row cap.  The connection is opened ``read_only``.

Database selection:

- ``EAE_MCP_DUCKDB_PATH`` when set;
- otherwise the runtime database ``data/runtime/wwi.duckdb``.

If the file is missing the tool fails loudly; the server never creates an
empty database (same guarantee as the in-process SQL executor).
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from mcp.server.fastmcp import FastMCP

from src.core.sql_executor import SQLExecutor, default_database_path

mcp = FastMCP("eae-database")


def database_path() -> Path:
    raw = os.environ.get("EAE_MCP_DUCKDB_PATH", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return default_database_path()


@mcp.tool()
def list_tables() -> list[str]:
    """List user tables in the configured DuckDB database."""
    with SQLExecutor(db_path=database_path()) as executor:
        return executor.list_tables()


@mcp.tool()
def query(sql: str, max_rows: int = 200) -> dict:
    """Run one read-only SELECT/WITH statement and return columns + rows."""
    limit = max(1, min(int(max_rows), 1000))
    with SQLExecutor(db_path=database_path(), max_rows=limit) as executor:
        payload = executor.execute(sql)
    return {
        "sql": payload["sql"],
        "columns": payload["columns"],
        "rows": _jsonable(payload["rows"]),
        "row_count": payload["row_count"],
        "truncated": payload["truncated"],
        "execution_time_ms": payload["execution_time_ms"],
    }


def _jsonable(rows: list[Any]) -> list[Any]:
    try:
        return json.loads(json.dumps(rows, ensure_ascii=False, default=str))
    except (TypeError, ValueError):
        return [list(row) if isinstance(row, (list, tuple)) else row for row in rows]


if __name__ == "__main__":
    mcp.run(transport="stdio")
