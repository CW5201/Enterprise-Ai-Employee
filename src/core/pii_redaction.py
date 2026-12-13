"""Unified PII redaction for logs, API projections, reports and exports.

The analysis pipeline legitimately handles business text that may contain
personal data (customer names next to an e-mail address, a phone number in a
document, a bank card in a ticket).  Phase 6.3 makes one policy decide how that
data is masked on every *output* path:

- log records (standard ``logging``)
- the one-shot chat response and the SSE stream
- the task history / audit ledger / trace records
- assembled Markdown reports and their download

The module is intentionally dependency-free (standard library only) and has no
side effects at import time.  :func:`install_log_redaction` wires the logging
filter, and the API layer calls :func:`redact_value` / :func:`redact_text` at the
points where data leaves the server.

Design rules:

- **Matching is conservative.**  Only patterns with a clear shape are masked
  (e-mail, mainland mobile number, 18-digit ID with a valid checksum, bank card
  that passes Luhn, IPv4).  We never try to guess personal names: doing so would
  corrupt ordinary business answers.
- **Masking is explicit.**  A hit is replaced with a stable tag such as
  ``[EMAIL_REDACTED]`` so a log line stays readable and tests can assert the
  policy without depending on the original value.
- **Sensitive keys win.**  A dictionary key such as ``password`` / ``token`` is
  replaced wholesale with ``***``, matching the pre-6.3 MCP / Skill audit
  behaviour.
- **Disable-able.**  ``pii_redaction.enabled=false`` restores pre-6.3 output
  byte-for-byte, which is what a rollback needs.
"""

from __future__ import annotations

import logging
import re
import threading
from dataclasses import dataclass
from typing import Any

from src.core.config_loader import get_settings

__all__ = [
    "PIIPolicy",
    "PIIRedactionFilter",
    "SECRET_MASK",
    "get_pii_policy",
    "install_log_redaction",
    "is_sensitive_key",
    "policy_from_settings",
    "redact_text",
    "redact_value",
    "remove_log_redaction",
    "reset_pii_policy",
]

SECRET_MASK = "***"

TAG_EMAIL = "[EMAIL_REDACTED]"
TAG_PHONE = "[PHONE_REDACTED]"
TAG_ID_CARD = "[ID_CARD_REDACTED]"
TAG_BANK_CARD = "[BANK_CARD_REDACTED]"
TAG_IP = "[IP_REDACTED]"

# Dictionary keys whose *value* is a credential, never business data.  The
# marker match is deliberately broad: ``x-api-key`` and ``refresh_token`` are
# sensitive too.
_SENSITIVE_KEY_MARKERS: tuple[str, ...] = (
    "password",
    "passwd",
    "secret",
    "token",
    "api_key",
    "apikey",
    "authorization",
    "credential",
    "private_key",
    "access_key",
)

_EMAIL_RE = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+"
    r"(?:\.[A-Za-z0-9-]+)+(?![A-Za-z0-9.-])"
)

_CN_MOBILE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")

_CN_ID_RE = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")

# 16-19 digits, optionally grouped with spaces or hyphens.  The Luhn check in
# the replacement function rejects the many long numbers that are not cards.
_BANK_CARD_RE = re.compile(r"(?<![\d-])(?:\d[ -]?){15,18}\d(?![\d-])")

_IPV4_RE = re.compile(
    r"(?<![\d.])"
    r"(?:(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)\.){3}"
    r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
    r"(?![\d.])"
)

_CN_ID_WEIGHTS = (7, 9, 10, 5, 8, 4, 2, 1, 6, 3, 7, 9, 10, 5, 8, 4, 2)
_CN_ID_CHECK = "10X98765432"


@dataclass(frozen=True)
class PIIPolicy:
    """Runtime policy for text redaction (Phase 6.3)."""

    enabled: bool = True
    redact_email: bool = True
    redact_phone: bool = True
    redact_id_card: bool = True
    redact_bank_card: bool = True
    redact_ip: bool = True
    redact_secrets: bool = True
    redact_logs: bool = True


def policy_from_settings(settings: Any) -> PIIPolicy:
    """Build a :class:`PIIPolicy` from typed ``pii_redaction`` settings."""
    section = getattr(settings, "pii_redaction", None)
    if section is None:
        return PIIPolicy()
    return PIIPolicy(
        enabled=bool(getattr(section, "enabled", True)),
        redact_email=bool(getattr(section, "redact_email", True)),
        redact_phone=bool(getattr(section, "redact_phone", True)),
        redact_id_card=bool(getattr(section, "redact_id_card", True)),
        redact_bank_card=bool(getattr(section, "redact_bank_card", True)),
        redact_ip=bool(getattr(section, "redact_ip", True)),
        redact_secrets=bool(getattr(section, "redact_secrets", True)),
        redact_logs=bool(getattr(section, "redact_logs", True)),
    )


_policy: PIIPolicy | None = None
_policy_lock = threading.RLock()


def get_pii_policy() -> PIIPolicy:
    """Return the process-wide policy, loading config on first use."""
    global _policy
    with _policy_lock:
        if _policy is None:
            try:
                _policy = policy_from_settings(get_settings())
            except Exception:  # noqa: BLE001 - redaction must not depend on config
                logging.getLogger("eae.pii").warning(
                    "could not load pii_redaction settings; using defaults",
                    exc_info=True,
                )
                _policy = PIIPolicy()
        return _policy


def reset_pii_policy() -> None:
    """Forget the cached policy (tests / settings changes)."""
    global _policy
    with _policy_lock:
        _policy = None


# ---------------------------------------------------------------------------
# Key masking
# ---------------------------------------------------------------------------


def is_sensitive_key(key: Any) -> bool:
    """Whether a mapping key names a credential rather than business data."""
    lowered = str(key).lower().replace("-", "_")
    return any(marker in lowered for marker in _SENSITIVE_KEY_MARKERS)


# ---------------------------------------------------------------------------
# Text patterns
# ---------------------------------------------------------------------------


def _valid_cn_id(value: str) -> bool:
    """Validate the ISO 7064 MOD 11-2 checksum of an 18-digit ID number."""
    if not re.fullmatch(r"\d{17}[\dXx]", value):
        return False
    total = sum(int(value[i]) * _CN_ID_WEIGHTS[i] for i in range(17))
    return value[17].upper() == _CN_ID_CHECK[total % 11]


def _luhn_ok(digits: str) -> bool:
    total = 0
    parity = len(digits) % 2
    for index, char in enumerate(digits):
        value = int(char)
        if index % 2 == parity:
            value *= 2
            if value > 9:
                value -= 9
        total += value
    return total % 10 == 0


def _replace_cn_ids(text: str) -> str:
    def repl(match: re.Match[str]) -> str:
        value = match.group(0)
        return TAG_ID_CARD if _valid_cn_id(value) else value

    return _CN_ID_RE.sub(repl, text)


def _replace_bank_cards(text: str) -> str:
    def repl(match: re.Match[str]) -> str:
        raw = match.group(0)
        digits = re.sub(r"[ -]", "", raw)
        if 16 <= len(digits) <= 19 and _luhn_ok(digits):
            return TAG_BANK_CARD
        return raw

    return _BANK_CARD_RE.sub(repl, text)


def redact_text(text: Any, *, policy: PIIPolicy | None = None) -> Any:
    """Mask PII patterns in *text*.

    Non-string values pass through unchanged so callers can use this on an
    optional field without an ``isinstance`` check.  The function is
    idempotent: tags contain none of the matched patterns.
    """
    if not isinstance(text, str) or not text:
        return text
    policy = policy or get_pii_policy()
    if not policy.enabled:
        return text

    out = text
    if policy.redact_email:
        out = _EMAIL_RE.sub(TAG_EMAIL, out)
    if policy.redact_phone:
        out = _CN_MOBILE_RE.sub(TAG_PHONE, out)
    if policy.redact_id_card:
        out = _replace_cn_ids(out)
    if policy.redact_bank_card:
        out = _replace_bank_cards(out)
    if policy.redact_ip:
        out = _IPV4_RE.sub(TAG_IP, out)
    return out


def redact_value(value: Any, *, policy: PIIPolicy | None = None) -> Any:
    """Recursively redact strings and sensitive keys in a JSON-like value."""
    policy = policy or get_pii_policy()
    if not policy.enabled:
        return value
    if isinstance(value, dict):
        return {
            key: (
                SECRET_MASK
                if policy.redact_secrets and is_sensitive_key(key)
                else redact_value(item, policy=policy)
            )
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple, set)):
        return [redact_value(item, policy=policy) for item in value]
    if isinstance(value, str):
        return redact_text(value, policy=policy)
    return value


# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------


class PIIRedactionFilter(logging.Filter):
    """Redact PII from a log record's message and formatting arguments."""

    def __init__(self, policy: PIIPolicy | None = None) -> None:
        super().__init__()
        self._policy = policy

    def filter(self, record: logging.LogRecord) -> bool:  # noqa: A003 - stdlib API
        policy = self._policy or get_pii_policy()
        if not policy.enabled or not policy.redact_logs:
            return True
        try:
            message = record.getMessage()
        except Exception:  # noqa: BLE001 - a malformed record must still log
            message = str(record.msg)
        redacted = redact_text(message, policy=policy)
        if redacted != message:
            # ``str`` avoids re-formatting the already rendered message with a
            # stale args tuple.
            record.msg = redacted
            record.args = ()
        if record.exc_text:
            record.exc_text = redact_text(record.exc_text, policy=policy)
        return True


def _attach_filter(logger: logging.Logger, flt: PIIRedactionFilter) -> None:
    if not any(isinstance(item, PIIRedactionFilter) for item in logger.filters):
        logger.addFilter(flt)
    for handler in logger.handlers:
        if not any(
            isinstance(item, PIIRedactionFilter) for item in handler.filters
        ):
            handler.addFilter(flt)


def install_log_redaction(
    *, logger: logging.Logger | None = None,
) -> PIIRedactionFilter:
    """Install :class:`PIIRedactionFilter` on the application loggers.

    Called once when the API app is created.  The filter is attached to every
    existing logger in the ``eae`` / ``uvicorn`` namespaces *and* to their
    handlers, because a logger-level filter only sees records emitted by that
    exact logger (child records propagate, ancestor filters do not run).

    The operation is idempotent: creating the app repeatedly (tests) does not
    stack filters.
    """
    flt = PIIRedactionFilter()
    targets: list[logging.Logger] = [logger or logging.getLogger()]
    if logger is None:
        for name, candidate in list(logging.Logger.manager.loggerDict.items()):
            if not isinstance(candidate, logging.Logger):
                continue
            if (
                name == "eae"
                or name.startswith("eae.")
                or name == "uvicorn"
                or name.startswith("uvicorn.")
            ):
                targets.append(candidate)
    for target in targets:
        _attach_filter(target, flt)
    return flt


def remove_log_redaction() -> None:
    """Remove installed PII filters (mainly useful in tests)."""
    for name, candidate in list(logging.Logger.manager.loggerDict.items()):
        if not isinstance(candidate, logging.Logger):
            continue
        if not (
            name == "eae" or name.startswith("eae.")
            or name == "uvicorn" or name.startswith("uvicorn.")
        ):
            continue
        candidate.filters = [
            item for item in candidate.filters
            if not isinstance(item, PIIRedactionFilter)
        ]
        for handler in candidate.handlers:
            handler.filters = [
                item for item in handler.filters
                if not isinstance(item, PIIRedactionFilter)
            ]
    root = logging.getLogger()
    root.filters = [
        item for item in root.filters if not isinstance(item, PIIRedactionFilter)
    ]
    for handler in root.handlers:
        handler.filters = [
            item for item in handler.filters
            if not isinstance(item, PIIRedactionFilter)
        ]
