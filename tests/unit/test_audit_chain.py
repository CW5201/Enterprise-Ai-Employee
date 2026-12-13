"""Phase 6.4 audit ledger hash chain: primitives, memory ledger and API."""

from __future__ import annotations

import os
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from src.core.audit_chain import (
    GENESIS_PREV_HASH,
    canonical_payload,
    compute_record_hash,
    link_record,
    verify_chain,
)


def _record(pk: str, *, tool: str = "sql", ok: bool = True) -> dict:
    return {
        "id": pk,
        "department_id": None,
        "request_id": f"req-{pk}",
        "question": f"question {pk}",
        "tool": tool,
        "ok": ok,
        "error": None,
        "evidence_ref": f"ev-{pk}",
        "duration_ms": 1.5,
        "audit_id": f"req-{pk}-step1",
        "input": {"sql": "SELECT 1"},
        "created_at": "2026-01-01T00:00:00Z",
    }


def _chain(records: list[dict]) -> list[dict]:
    """Return copies of *records* linked into a valid chain."""
    linked: list[dict] = []
    prev = GENESIS_PREV_HASH
    for record in records:
        item = dict(record)
        item["prev_hash"], item["record_hash"] = link_record(prev, item)
        prev = item["record_hash"]
        linked.append(item)
    return linked


@pytest.mark.unit
class TestAuditChainPrimitives:
    def test_canonical_payload_is_deterministic_and_field_ordered(self) -> None:
        first = canonical_payload(_record("a1"))
        second = canonical_payload(dict(reversed(list(_record("a1").items()))))
        assert first == second
        assert first.startswith('{"audit_id":')

    def test_canonical_payload_ignores_chain_and_seq_fields(self) -> None:
        record = _record("a1")
        baseline = canonical_payload(record)
        polluted = dict(record, seq=99, prev_hash="x", record_hash="y")
        assert canonical_payload(polluted) == baseline

    def test_hash_changes_when_a_chained_field_changes(self) -> None:
        assert compute_record_hash(GENESIS_PREV_HASH, _record("a1")) != (
            compute_record_hash(GENESIS_PREV_HASH, _record("a1", tool="rag"))
        )

    def test_hash_depends_on_the_previous_link(self) -> None:
        record = _record("a1")
        assert compute_record_hash(GENESIS_PREV_HASH, record) != (
            compute_record_hash("f" * 64, record)
        )

    def test_input_key_order_does_not_change_the_hash(self) -> None:
        left = _record("a1")
        left["input"] = {"a": 1, "b": 2}
        right = _record("a1")
        right["input"] = {"b": 2, "a": 1}
        assert compute_record_hash(GENESIS_PREV_HASH, left) == (
            compute_record_hash(GENESIS_PREV_HASH, right)
        )

    def test_link_record_uses_genesis_for_an_empty_chain(self) -> None:
        prev, digest = link_record(None, _record("a1"))
        assert prev == GENESIS_PREV_HASH
        assert len(digest) == 64

    def test_verify_accepts_a_valid_chain(self) -> None:
        result = verify_chain(_chain([_record("a1"), _record("a2"), _record("a3")]))
        assert result.ok is True
        assert result.count == 3
        assert result.chained == 3
        assert result.legacy == 0
        assert result.anchored is True
        assert result.head is not None
        assert result.broken_at is None

    def test_verify_detects_a_tampered_field(self) -> None:
        chain = _chain([_record("a1"), _record("a2")])
        chain[0]["question"] = "rewritten"
        result = verify_chain(chain)
        assert result.ok is False
        assert result.broken_at == "a1"
        assert result.reason == "record content does not match record_hash"

    def test_verify_detects_a_broken_link(self) -> None:
        chain = _chain([_record("a1"), _record("a2")])
        chain[1]["prev_hash"] = "f" * 64
        result = verify_chain(chain)
        assert result.ok is False
        assert result.broken_at == "a2"
        assert result.reason == "prev_hash does not match the previous record_hash"

    def test_legacy_rows_are_counted_not_reported_as_corruption(self) -> None:
        legacy = dict(_record("old"))
        chain = _chain([_record("a1")])
        result = verify_chain([legacy, *chain])
        assert result.ok is True
        assert result.legacy == 1
        assert result.chained == 1
        # The chain starts at genesis on the first row written after the
        # upgrade, so it is anchored even though older rows are unhashed.
        assert result.anchored is True

    def test_verify_empty_ledger_is_ok(self) -> None:
        result = verify_chain([])
        assert result.ok is True
        assert result.count == 0
        assert result.head is None
        assert result.anchored is False


@pytest.fixture(scope="module")
def client() -> Iterator[TestClient]:
    os.environ["EAE_RAG_BACKEND"] = "fake"
    os.environ["AUDIT_STORE_BACKEND"] = "memory"
    os.environ.pop("RATE_LIMIT_ENABLED", None)
    from src.api.main import create_app

    yield TestClient(create_app())


@pytest.fixture(autouse=True)
def _clean_ledger() -> Iterator[None]:
    from src.api.routes import audit as audit_route

    audit_route._audit_logs.clear()
    audit_route._audit_seq = 0
    yield
    audit_route._audit_logs.clear()
    audit_route._audit_seq = 0


@pytest.mark.unit
class TestAuditMemoryChain:
    def _seed(self) -> None:
        from src.api.routes.audit import record_tool_calls

        record_tool_calls(
            request_id="req-1",
            question="Q1",
            tool_calls=[
                {"tool": "sql", "ok": True, "input": {"sql": "SELECT 1"}},
                {"tool": "rag", "ok": False, "error": "down", "input": {}},
            ],
        )
        record_tool_calls(
            request_id="req-2",
            question="Q2",
            tool_calls=[{"tool": "kg", "ok": True, "input": {}}],
        )

    def test_rows_are_hashed_and_linked(self) -> None:
        from src.api.routes import audit as audit_route

        self._seed()
        ordered = sorted(audit_route._audit_logs.values(), key=lambda r: r["seq"])
        assert ordered[0]["prev_hash"] == GENESIS_PREV_HASH
        for previous, current in zip(ordered, ordered[1:], strict=False):
            assert current["prev_hash"] == previous["record_hash"]
        assert verify_chain(ordered).ok is True

    def test_list_projection_does_not_expose_chain_columns(
        self, client: TestClient,
    ) -> None:
        self._seed()
        body = client.get("/api/audit").json()
        assert "record_hash" not in body[0]
        assert "prev_hash" not in body[0]

    def test_verify_endpoint_reports_ok(self, client: TestClient) -> None:
        self._seed()
        response = client.get("/api/audit/verify")
        assert response.status_code == 200
        body = response.json()
        assert body["ok"] is True
        assert body["count"] == 3
        assert body["chained"] == 3
        assert body["anchored"] is True
        assert len(body["head"]) == 64

    def test_verify_endpoint_reports_tampering(
        self, client: TestClient,
    ) -> None:
        from src.api.routes import audit as audit_route

        self._seed()
        oldest = min(audit_route._audit_logs.values(), key=lambda r: r["seq"])
        oldest["tool"] = "tampered"

        body = client.get("/api/audit/verify").json()
        assert body["ok"] is False
        assert body["broken_at"] == oldest["id"]

    def test_verify_endpoint_does_not_shadow_detail_lookup(
        self, client: TestClient,
    ) -> None:
        self._seed()
        record_id = next(iter(client.get("/api/audit").json()))["id"]
        assert client.get(f"/api/audit/{record_id}").status_code == 200
        assert client.get("/api/audit/does-not-exist").status_code == 404
