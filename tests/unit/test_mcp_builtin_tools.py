"""Phase 2.2 unit tests for the built-in MCP server helpers."""

from __future__ import annotations

import datetime
import decimal
from pathlib import Path

import pytest


def test_filesystem_resolve_stays_inside_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.mcp.servers import filesystem

    monkeypatch.setenv("EAE_MCP_FS_ROOT", str(tmp_path))
    (tmp_path / "ok.txt").write_text("x", encoding="utf-8")

    assert filesystem._resolve("ok.txt") == (tmp_path / "ok.txt").resolve()
    assert filesystem._resolve(".") == filesystem.sandbox_root()
    with pytest.raises(ValueError):
        filesystem._resolve("../escape.txt")


def test_filesystem_relative_does_not_leak_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from src.mcp.servers import filesystem

    monkeypatch.setenv("EAE_MCP_FS_ROOT", str(tmp_path))
    nested = tmp_path / "sub" / "a.txt"
    nested.parent.mkdir()
    nested.write_text("a", encoding="utf-8")

    assert filesystem._relative(nested.resolve()) == "sub/a.txt"


def test_database_jsonable_converts_non_json_types() -> None:
    from src.mcp.servers.database import _jsonable

    rows = [(decimal.Decimal("1.50"), datetime.date(2026, 1, 2))]
    assert _jsonable(rows) == [["1.50", "2026-01-02"]]
