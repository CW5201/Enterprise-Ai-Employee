"""Emit a GitHub Actions ``::error::`` annotation from the tail of a log file.

CI wrappers capture a step's output to a file and call this helper on failure.
The annotation then shows up in the check-run annotations API / PR Checks tab
even when the full log is not downloadable (e.g. from an unauthenticated
client), which makes failed gates diagnosable without a token.

Usage::

    python .github/scripts/annotate.py "pytest exit 2" /tmp/pytest.log [lines]
"""

from __future__ import annotations

import sys
from pathlib import Path


def _escape(text: str) -> str:
    """Escape the characters GitHub workflow commands treat specially."""
    return (
        text.replace("%", "%25")
        .replace("\r", "%0D")
        .replace("\n", "%0A")
    )


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: annotate.py <title> <logfile> [lines]", file=sys.stderr)
        return 2
    title = sys.argv[1]
    log = Path(sys.argv[2])
    lines = int(sys.argv[3]) if len(sys.argv) > 3 else 60
    text = log.read_text(encoding="utf-8", errors="replace") if log.exists() else ""
    tail = "\n".join(text.splitlines()[-lines:])
    print(f"::error title={title}::{_escape(tail)[:4000]}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
