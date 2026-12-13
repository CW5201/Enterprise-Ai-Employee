"""Tamper-evident audit ledger (Phase 6.4).

The tool-call audit ledger is only useful if an operator can tell whether a row
was edited or deleted after the fact.  This module implements a simple,
dependency-free SHA-256 hash chain:

``record_hash = sha256(prev_hash + "\\n" + canonical(record))``

where ``canonical(record)`` is a deterministic JSON serialisation of the fields
that are actually persisted (``id``, department, question, tool, result, input,
timestamp, ...).  Each new row links to the previous row's ``record_hash``, so
changing any stored field breaks the chain at that row.

Design notes:

- **The chain hashes the stored (already redacted) projection.**  Phase 6.3
  masks PII before a row reaches the repository, so the chain protects exactly
  the bytes the API serves — no raw business rows are pulled back in.
- **Ordering uses the database ``seq``** (memory rows carry the same monotonic
  counter).  The chain itself never hashes ``seq`` because PostgreSQL assigns
  it at insert time, after the route has built the record.
- **Rows written before Phase 6.4 have no hash.**  They are reported as
  ``legacy`` and the verifier only checks links between hashed rows, so an
  upgrade does not require rewriting history.  A truncated ledger (pruning)
  simply loses its anchor (``anchored=False``) instead of reporting corruption.
- **Verification is read-only.**  It never repairs, deletes or rewrites a row.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

__all__ = [
    "GENESIS_PREV_HASH",
    "AuditChainVerification",
    "canonical_payload",
    "compute_record_hash",
    "link_record",
    "verify_chain",
]

#: ``prev_hash`` of the first row in a chain.  Chosen so the field is always a
#: 64-character hex string (same shape as a real digest).
GENESIS_PREV_HASH = "0" * 64

#: Fields covered by the digest.  ``seq`` is intentionally excluded (database
#: assigned); ``prev_hash`` / ``record_hash`` are outputs, not inputs.
_CHAINED_FIELDS: tuple[str, ...] = (
    "id",
    "department_id",
    "request_id",
    "question",
    "tool",
    "ok",
    "error",
    "evidence_ref",
    "duration_ms",
    "audit_id",
    "input",
    "created_at",
)


def _normalise(value: Any) -> Any:
    """Coerce a field to a JSON-stable shape.

    ``created_at`` may arrive as ``str`` (memory / route) or ``datetime``
    (repository values); both are rendered with the API's ISO-8601 format so
    the digest is identical regardless of the storage backend.
    """
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, (dict, list, tuple)):
        # Keep the structure so ``json.dumps(sort_keys=True)`` normalises key
        # order recursively (``str(dict)`` would preserve insertion order).
        return value
    fmt = getattr(value, "strftime", None)
    if fmt is not None and hasattr(value, "tzinfo"):
        # datetime -> the exact format ``format_timestamp`` persists.
        from src.db.repositories.task_repository import format_timestamp

        return format_timestamp(value)
    return str(value)


def canonical_payload(record: dict[str, Any]) -> str:
    """Return the deterministic JSON string a record hash is computed over."""
    payload = {
        field: _normalise(record.get(field)) for field in _CHAINED_FIELDS
    }
    return json.dumps(
        payload,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        default=str,
    )


def compute_record_hash(prev_hash: str, record: dict[str, Any]) -> str:
    """Compute the SHA-256 digest of *record* chained to *prev_hash*."""
    material = f"{prev_hash}\n{canonical_payload(record)}".encode()
    return hashlib.sha256(material).hexdigest()


def link_record(
    prev_hash: str | None, record: dict[str, Any],
) -> tuple[str, str]:
    """Return ``(prev_hash, record_hash)`` for a row appended to the chain."""
    previous = prev_hash or GENESIS_PREV_HASH
    return previous, compute_record_hash(previous, record)


@dataclass(frozen=True)
class AuditChainVerification:
    """Outcome of :func:`verify_chain` (serialisable for the API)."""

    ok: bool = True
    count: int = 0
    chained: int = 0
    legacy: int = 0
    head: str | None = None
    anchored: bool = False
    broken_at: str | None = None
    reason: str | None = None


def verify_chain(records: Iterable[dict[str, Any]]) -> AuditChainVerification:
    """Verify a ledger ordered oldest-first.

    ``ok`` is false only when a *hashed* row does not match its own digest or
    the previous link.  Legacy rows (pre-6.4, no hash) are skipped and counted;
    pruning the oldest rows only clears ``anchored``.
    """
    expected_prev: str | None = None
    head: str | None = None
    anchored = False
    count = 0
    chained = 0
    legacy = 0
    broken_at: str | None = None
    reason: str | None = None

    for record in records:
        count += 1
        stored_prev = record.get("prev_hash") or ""
        stored_hash = record.get("record_hash") or ""
        if not stored_hash:
            legacy += 1
            expected_prev = None
            continue
        if expected_prev is None:
            # First hashed row: only a genesis link is a fully anchored chain.
            anchored = stored_prev == GENESIS_PREV_HASH
        elif stored_prev != expected_prev:
            broken_at = str(record.get("id"))
            reason = "prev_hash does not match the previous record_hash"
        recomputed = compute_record_hash(stored_prev, record)
        if recomputed != stored_hash and broken_at is None:
            broken_at = str(record.get("id"))
            reason = "record content does not match record_hash"
        expected_prev = stored_hash
        head = stored_hash
        chained += 1

    return AuditChainVerification(
        ok=broken_at is None,
        count=count,
        chained=chained,
        legacy=legacy,
        head=head,
        anchored=anchored,
        broken_at=broken_at,
        reason=reason,
    )
