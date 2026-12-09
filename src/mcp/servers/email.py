"""Email MCP adapter (Phase 2.3).

Available only when an SMTP relay is configured; an unconfigured deployment
returns a structured ``unavailable`` response and **never** claims an email was
sent.  Sending is a side effect, so ``send_email`` is raised to ``high`` risk in
``config/settings.yaml`` via ``tool_overrides`` (admin-only until Phase 4 adds
an approval queue).

Configuration (environment of the server process):

- ``EAE_MCP_EMAIL_HOST`` — SMTP host (required).
- ``EAE_MCP_EMAIL_PORT`` — default ``587``.
- ``EAE_MCP_EMAIL_USER`` / ``EAE_MCP_EMAIL_PASSWORD`` — optional login.
- ``EAE_MCP_EMAIL_FROM`` — envelope sender (required).
- ``EAE_MCP_EMAIL_TLS`` — default ``true``; uses ``STARTTLS``.
- ``EAE_MCP_EMAIL_TIMEOUT`` — default ``15`` seconds.
"""

from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from typing import Any

from mcp.server.fastmcp import FastMCP

from src.mcp.servers.common import available, unavailable

mcp = FastMCP("eae-email")

_COMPONENT = "email"
_UNCONFIGURED = (
    "set EAE_MCP_EMAIL_HOST and EAE_MCP_EMAIL_FROM to enable email"
)


def _as_bool(raw: str, default: bool) -> bool:
    text = (raw or "").strip().lower()
    if not text:
        return default
    return text in {"1", "true", "yes", "on"}


def _smtp_config() -> dict[str, Any] | None:
    host = os.environ.get("EAE_MCP_EMAIL_HOST", "").strip()
    sender = os.environ.get("EAE_MCP_EMAIL_FROM", "").strip()
    if not host or not sender:
        return None
    raw_port = os.environ.get("EAE_MCP_EMAIL_PORT", "587").strip()
    try:
        port = int(raw_port)
    except ValueError:
        port = 587
    raw_timeout = os.environ.get("EAE_MCP_EMAIL_TIMEOUT", "15").strip()
    try:
        timeout = max(1.0, float(raw_timeout))
    except ValueError:
        timeout = 15.0
    return {
        "host": host,
        "port": port,
        "user": os.environ.get("EAE_MCP_EMAIL_USER", "").strip(),
        "password": os.environ.get("EAE_MCP_EMAIL_PASSWORD", ""),
        "sender": sender,
        "tls": _as_bool(os.environ.get("EAE_MCP_EMAIL_TLS", ""), True),
        "timeout": timeout,
    }


def _recipients(to: str) -> list[str]:
    parts = [part.strip() for part in (to or "").replace(";", ",").split(",")]
    recipients = [part for part in parts if part and "@" in part]
    if not recipients:
        raise ValueError("`to` must contain at least one email address")
    return recipients


def _build_message(
    config: dict[str, Any],
    to: str,
    subject: str,
    body: str,
) -> EmailMessage:
    recipients = _recipients(to)
    message = EmailMessage()
    message["From"] = config["sender"]
    message["To"] = ", ".join(recipients)
    message["Subject"] = (subject or "").strip() or "(no subject)"
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain="eae.local")
    message.set_content(body or "")
    return message


def deliver_email(
    config: dict[str, Any],
    to: str,
    subject: str,
    body: str,
) -> dict[str, Any]:
    """Send one plain-text email through the configured SMTP relay."""
    message = _build_message(config, to, subject, body)
    with smtplib.SMTP(
        config["host"], config["port"], timeout=config["timeout"],
    ) as client:
        if config["tls"]:
            client.starttls()
        if config["user"]:
            client.login(config["user"], config["password"])
        client.send_message(message)
    return {
        "available": True,
        "status": "sent",
        "sent": True,
        "message_id": str(message["Message-ID"]),
        "to": str(message["To"]),
        "subject": str(message["Subject"]),
    }


@mcp.tool()
def email_status() -> dict:
    """Report whether SMTP is configured (never sends anything)."""
    config = _smtp_config()
    if config is None:
        return unavailable(_COMPONENT, _UNCONFIGURED)
    return available(
        _COMPONENT,
        host=config["host"],
        port=config["port"],
        sender=config["sender"],
        authenticated=bool(config["user"]),
        tls=bool(config["tls"]),
    )


@mcp.tool()
def send_email(to: str, subject: str, body: str) -> dict:
    """Send one plain-text email (high risk; admin-only until approvals)."""
    config = _smtp_config()
    if config is None:
        payload = unavailable(_COMPONENT, _UNCONFIGURED)
        payload["sent"] = False
        return payload
    return deliver_email(config, to, subject, body)


if __name__ == "__main__":
    mcp.run(transport="stdio")
