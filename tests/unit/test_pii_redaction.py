"""Phase 6.3 unified PII redaction: primitives, log filter and output paths.

The tests pin the *mechanism* (patterns, key masking, logging) and the
integration points that matter for disclosure: chat evidence projection, task
history, audit ledger, trace records and report assembly / download.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest

from src.core.config_loader import PIISettings
from src.core.pii_redaction import (
    SECRET_MASK,
    TAG_BANK_CARD,
    TAG_EMAIL,
    TAG_ID_CARD,
    TAG_IP,
    TAG_PHONE,
    PIIPolicy,
    PIIRedactionFilter,
    get_pii_policy,
    install_log_redaction,
    policy_from_settings,
    redact_text,
    redact_value,
    remove_log_redaction,
    reset_pii_policy,
)

_EMAIL = "alice@example.com"
_PHONE = "13812345678"
_ID_CARD = "11010519491231002X"
_BANK_CARD = "4111 1111 1111 1111"
_IP = "192.168.1.10"


@pytest.fixture(autouse=True)
def _reset_policy() -> Iterator[None]:
    reset_pii_policy()
    yield
    remove_log_redaction()
    reset_pii_policy()


@pytest.mark.unit
class TestRedactText:
    def test_email_is_masked(self) -> None:
        assert redact_text(f"联系 {_EMAIL} 获取材料") == (
            f"联系 {TAG_EMAIL} 获取材料"
        )

    def test_cn_mobile_is_masked(self) -> None:
        assert redact_text(f"电话 {_PHONE}") == f"电话 {TAG_PHONE}"

    def test_valid_cn_id_is_masked(self) -> None:
        assert redact_text(f"身份证 {_ID_CARD}") == f"身份证 {TAG_ID_CARD}"

    def test_invalid_18_digit_number_is_not_treated_as_id(self) -> None:
        invalid = "123456789012345678"
        assert redact_text(invalid) == invalid

    def test_luhn_valid_bank_card_is_masked(self) -> None:
        assert redact_text(f"卡号 {_BANK_CARD}") == f"卡号 {TAG_BANK_CARD}"

    def test_long_number_without_luhn_is_kept(self) -> None:
        assert redact_text("流水号 1234567890123456789") == (
            "流水号 1234567890123456789"
        )

    def test_ipv4_is_masked(self) -> None:
        assert redact_text(f"服务器 {_IP} 不可达") == f"服务器 {TAG_IP} 不可达"

    def test_benign_business_text_is_unchanged(self) -> None:
        text = "2025 年 6 月销售额为 12345 元，环比增长 8%。"
        assert redact_text(text) == text

    def test_non_string_values_pass_through(self) -> None:
        assert redact_text(None) is None
        assert redact_text(16) == 16

    def test_disabled_policy_returns_input_unchanged(self) -> None:
        policy = PIIPolicy(enabled=False)
        text = f"{_EMAIL} {_PHONE} {_ID_CARD}"
        assert redact_text(text, policy=policy) == text

    def test_redaction_is_idempotent(self) -> None:
        once = redact_text(f"{_EMAIL} {_PHONE} {_IP}")
        assert redact_text(once) == once


@pytest.mark.unit
class TestRedactValue:
    def test_sensitive_keys_are_masked_wholesale(self) -> None:
        value = {
            "password": "p@ss",
            "refresh_token": "tok",
            "x-api-key": "key",
            "Authorization": "Bearer abc",
            "note": f"call {_PHONE}",
            "count": 3,
        }
        out = redact_value(value)
        assert out["password"] == SECRET_MASK
        assert out["refresh_token"] == SECRET_MASK
        assert out["x-api-key"] == SECRET_MASK
        assert out["Authorization"] == SECRET_MASK
        assert out["note"] == f"call {TAG_PHONE}"
        assert out["count"] == 3

    def test_nested_lists_and_dicts_are_redacted(self) -> None:
        out = redact_value({"rows": [{"email": _EMAIL}, {"ip": _IP}]})
        assert out["rows"][0]["email"] == TAG_EMAIL
        assert out["rows"][1]["ip"] == TAG_IP

    def test_disabled_policy_leaves_structure_unchanged(self) -> None:
        policy = PIIPolicy(enabled=False)
        value = {"email": _EMAIL, "password": "x"}
        assert redact_value(value, policy=policy) == value


@pytest.mark.unit
class TestLogFilter:
    def test_message_and_args_are_redacted(self) -> None:
        record = logging.LogRecord(
            "eae.test", logging.INFO, __file__, 1,
            "contact %s from %s", (_EMAIL, _IP), None,
        )
        assert PIIRedactionFilter().filter(record) is True
        message = record.getMessage()
        assert TAG_EMAIL in message
        assert TAG_IP in message
        assert _EMAIL not in message
        assert record.args == ()

    def test_exception_text_is_redacted(self) -> None:
        record = logging.LogRecord(
            "eae.test", logging.ERROR, __file__, 1, "boom", (), None,
        )
        record.exc_text = f"Traceback ... {_PHONE}"
        PIIRedactionFilter().filter(record)
        assert TAG_PHONE in record.exc_text
        assert _PHONE not in record.exc_text

    def test_disabled_log_policy_keeps_the_record(self) -> None:
        record = logging.LogRecord(
            "eae.test", logging.INFO, __file__, 1, "u=%s", (_EMAIL,), None,
        )
        policy = PIIPolicy(redact_logs=False)
        PIIRedactionFilter(policy).filter(record)
        assert record.getMessage() == f"u={_EMAIL}"
        assert record.args == (_EMAIL,)

    def test_install_is_idempotent(self) -> None:
        logger = logging.getLogger("eae.test.pii")
        install_log_redaction()
        first = sum(
            isinstance(item, PIIRedactionFilter) for item in logger.filters
        )
        install_log_redaction()
        second = sum(
            isinstance(item, PIIRedactionFilter) for item in logger.filters
        )
        assert first == 1
        assert second == 1


@pytest.mark.unit
class TestPolicySettings:
    def test_defaults_are_enabled(self) -> None:
        policy = policy_from_settings(PIISettings())
        assert policy.enabled is True
        assert policy.redact_email is True
        assert policy.redact_logs is True

    def test_strings_are_parsed(self) -> None:
        settings = PIISettings.from_dict({
            "enabled": "false",
            "redact_email": "0",
            "redact_logs": "false",
        })
        assert settings.enabled is False
        assert settings.redact_email is False
        assert settings.redact_logs is False

    def test_runtime_policy_is_cached_and_resettable(self) -> None:
        first = get_pii_policy()
        assert get_pii_policy() is first
        reset_pii_policy()
        assert get_pii_policy() is not first


@pytest.mark.unit
class TestOutputPaths:
    def test_chat_evidence_preview_is_redacted(self) -> None:
        from src.api.redaction import sanitize_evidence

        out = sanitize_evidence(
            {
                "source_type": "rag",
                "source_ref": f"doc/{_EMAIL}",
                "content": f"联系人 {_PHONE}，邮箱 {_EMAIL}",
            }
        )
        assert TAG_PHONE in out["payload"]["preview"]
        assert TAG_EMAIL in out["payload"]["preview"]
        assert _EMAIL not in out["source_ref"]

    def test_sse_payload_answer_is_redacted(self) -> None:
        from src.api.routes.chat_stream import _safe_payload

        payload = _safe_payload(
            "answer",
            {"answer": f"联系 {_PHONE}", "status": "completed"},
        )
        assert payload["answer"] == f"联系 {TAG_PHONE}"

    def test_task_history_masks_question_and_answer(self) -> None:
        from src.api.routes import tasks as tasks_route

        tasks_route._tasks.clear()
        out = tasks_route.record_task(
            question=f"查一下 {_EMAIL} 的订单",
            answer=f"已通知 {_PHONE}",
            status="completed",
        )
        assert TAG_EMAIL in out.question
        assert TAG_PHONE in out.answer
        stored = tasks_route._tasks[out.id]
        assert _EMAIL not in stored["question"]
        assert _PHONE not in stored["answer"]

    def test_audit_ledger_masks_question_error_and_input(self) -> None:
        from src.api.routes import audit as audit_route

        audit_route._audit_logs.clear()
        audit_route.record_tool_calls(
            request_id="req-pii",
            question=f"联系 {_EMAIL}",
            tool_calls=[
                {
                    "tool": "rag",
                    "ok": False,
                    "error": f"failed for {_PHONE}",
                    "evidence_ref": f"doc/{_EMAIL}",
                    "input": {"query": f"call {_PHONE}", "token": "secret"},
                }
            ],
        )
        record = max(
            audit_route._audit_logs.values(), key=lambda item: item["seq"]
        )
        assert TAG_EMAIL in record["question"]
        assert TAG_PHONE in record["error"]
        assert TAG_EMAIL in record["evidence_ref"]
        assert record["input"]["query"] == f"call {TAG_PHONE}"
        assert record["input"]["token"] == SECRET_MASK

    def test_report_detail_and_download_mask_pii(self) -> None:
        from src.api.routes import reports as reports_route

        reports_route._reports.clear()
        summary = reports_route.record_run_report(
            request_id="req-pii-report",
            question=f"汇总 {_EMAIL} 的工单",
            answer=f"请联系 {_PHONE}",
            evidence=[
                {
                    "source_type": "rag",
                    "source_ref": f"doc/{_EMAIL}",
                    "content": f"身份证 {_ID_CARD}",
                }
            ],
        )
        detail = reports_route.get_report(summary.id)
        assert TAG_EMAIL in detail.question
        assert TAG_PHONE in detail.markdown
        assert TAG_ID_CARD in detail.markdown
        assert _EMAIL not in detail.markdown
        assert _PHONE not in detail.markdown

        downloaded = reports_route.download_report(summary.id)
        assert TAG_PHONE in downloaded.body.decode("utf-8")
        assert _PHONE not in downloaded.body.decode("utf-8")

    def test_trace_records_mask_task_and_event_data(self) -> None:
        from src.trace.service import TraceService

        class _Repo:
            def __init__(self) -> None:
                self.model_calls: list[dict] = []
                self.events: list[dict] = []
                self.tools: list[dict] = []

            def add_model_calls(self, rows: list[dict]) -> None:
                self.model_calls.extend(rows)

            def add_task_events(self, rows: list[dict]) -> None:
                self.events.extend(rows)

            def add_tool_invocations(self, rows: list[dict]) -> None:
                self.tools.extend(rows)

        class _Usage:
            task = f"task for {_EMAIL}"
            node = "answer_generation"
            model = "demo"
            provider = "demo"
            prompt_tokens = 1
            completion_tokens = 1
            total_tokens = 2
            cost_usd = 0.0
            latency_ms = 1.0
            attempts = 1
            fallback_from = None
            offline = True
            estimated_tokens = False
            created_at = None

        repo = _Repo()
        service = TraceService(repo, enabled=True)
        service.record_model_usage(_Usage())
        service.record_event(
            "task_started", data={"contact": f"call {_PHONE}"},
        )
        service.record_tool_calls(
            [{"tool": "rag", "ok": True, "error": f"bad {_IP}"}],
            request_id="r1", task=f"task {_EMAIL}",
        )

        assert TAG_EMAIL in repo.model_calls[0]["task"]
        assert TAG_PHONE in repo.events[0]["data"]["contact"]
        assert TAG_EMAIL in repo.tools[0]["task"]
        assert TAG_IP in repo.tools[0]["error"]


@pytest.mark.unit
class TestReportToolPolicy:
    def test_report_tool_redacts_all_text_sections(self) -> None:
        from src.tools.report_tool import ReportTool

        out = ReportTool().run(
            answer=f"联系 {_PHONE}",
            evidence=[
                {
                    "source_type": "rag",
                    "source_ref": f"doc/{_EMAIL}",
                    "content": f"身份证 {_ID_CARD}",
                }
            ],
            question=f"汇总 {_EMAIL}",
        )
        markdown = out["data"]["report_markdown"]
        assert TAG_PHONE in markdown
        assert TAG_ID_CARD in markdown
        assert TAG_EMAIL in markdown
        assert _EMAIL not in markdown
        assert _PHONE not in markdown
