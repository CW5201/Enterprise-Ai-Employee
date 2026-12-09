"""Built-in filesystem MCP server (Phase 2.2).

Read-only access to a single sandbox root.  Every path is resolved (symlinks
included) and must stay inside the root; a traversal attempt raises a tool
error instead of reading an arbitrary host file.

Root selection:

- ``EAE_MCP_FS_ROOT`` when set (absolute or relative to the process cwd);
- otherwise ``data/mcp_sandbox`` under the project root.

Tools: ``list_files``, ``read_text``, ``stat``, ``sandbox_info``.  No write
tool is exposed in this phase.
"""

from __future__ import annotations

import os
from pathlib import Path

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("eae-filesystem")

_PROJECT_ROOT = Path(__file__).resolve().parents[3]
_DEFAULT_ROOT = _PROJECT_ROOT / "data" / "mcp_sandbox"


def sandbox_root() -> Path:
    raw = os.environ.get("EAE_MCP_FS_ROOT", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    return _DEFAULT_ROOT.resolve()


def _resolve(relative: str) -> Path:
    root = sandbox_root()
    text = (relative or ".").strip()
    candidate = (root / text).resolve()
    if candidate != root and root not in candidate.parents:
        raise ValueError(f"path {relative!r} escapes the sandbox root {root}")
    return candidate


def _relative(path: Path) -> str:
    root = sandbox_root()
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.name


@mcp.tool()
def sandbox_info() -> dict:
    """Describe the sandbox root and whether it exists."""
    root = sandbox_root()
    return {"root": str(root), "exists": root.is_dir()}


@mcp.tool()
def list_files(path: str = ".", recursive: bool = False) -> list[str]:
    """List files/directories under ``path`` (relative to the sandbox root)."""
    target = _resolve(path)
    if not target.exists():
        raise FileNotFoundError(f"path not found: {path}")
    if target.is_file():
        return [_relative(target)]
    if not target.is_dir():
        raise ValueError(f"not a regular file or directory: {path}")

    entries = target.rglob("*") if recursive else target.iterdir()
    result: list[str] = []
    for entry in sorted(entries):
        rel = _relative(entry)
        result.append(rel + "/" if entry.is_dir() else rel)
    return result


@mcp.tool()
def read_text(path: str, max_bytes: int = 65536) -> str:
    """Read a UTF-8 text file inside the sandbox (bounded by ``max_bytes``)."""
    target = _resolve(path)
    if not target.is_file():
        raise FileNotFoundError(f"file not found: {path}")
    limit = max(1, int(max_bytes))
    size = target.stat().st_size
    if size > limit:
        raise ValueError(
            f"file is {size} bytes, larger than max_bytes={limit}"
        )
    return target.read_text(encoding="utf-8", errors="replace")


@mcp.tool()
def stat(path: str) -> dict:
    """Return type and size for one path inside the sandbox."""
    target = _resolve(path)
    if not target.exists():
        raise FileNotFoundError(f"path not found: {path}")
    info = target.stat()
    return {
        "path": _relative(target),
        "is_file": target.is_file(),
        "is_dir": target.is_dir(),
        "size": info.st_size,
    }


if __name__ == "__main__":
    mcp.run(transport="stdio")
