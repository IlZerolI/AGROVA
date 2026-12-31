"""Email delivery for verification/reset messages.

Development default writes .eml files under ``data/mail`` and can return the link
in the API response (``AGROVA_DEV_SHOW_RESET_TOKENS=1``). Production should set
SMTP_* and disable the dev echo; if SMTP is not configured and the dev echo is
off, reset/verification requests fail closed with 503 rather than silently
dropping a security email.
"""
from __future__ import annotations

import logging
import smtplib
import uuid
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from .config import settings

logger = logging.getLogger("agrova.mail")


class EmailUnavailable(RuntimeError):
    pass


def _message(to: str, subject: str, text: str, html: str | None = None) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = f"{settings.smtp_from_name} <{settings.smtp_from}>"
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    return msg


def delivery_mode() -> str:
    if settings.smtp_host:
        return "smtp"
    if settings.dev_show_reset_tokens:
        return "file"
    return "unavailable"


def send_email(to: str, subject: str, text: str, html: str | None = None) -> dict[str, Any]:
    msg = _message(to, subject, text, html)
    mode = delivery_mode()
    if mode == "smtp":
        try:
            with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15) as client:
                if settings.smtp_starttls:
                    client.starttls()
                if settings.smtp_user:
                    client.login(settings.smtp_user, settings.smtp_password)
                client.send_message(msg)
            logger.info("email_sent transport=smtp to=%s subject=%s", _mask(to), subject)
            return {"transport": "smtp", "delivered": True}
        except Exception as exc:
            logger.error("email_smtp_failed to=%s error=%s", _mask(to), exc)
            raise EmailUnavailable("SMTP delivery failed") from exc

    if mode == "file":
        settings.mail_dir.mkdir(parents=True, exist_ok=True)
        path = settings.mail_dir / f"{uuid.uuid4().hex}.eml"
        path.write_bytes(msg.as_bytes())
        logger.info("email_stored transport=file to=%s subject=%s path=%s", _mask(to), subject, path)
        return {"transport": "file", "delivered": True, "path": str(path)}

    logger.error("email_unavailable to=%s subject=%s", _mask(to), subject)
    raise EmailUnavailable("Email delivery is not configured")


def _mask(address: str) -> str:
    name, _, domain = address.partition("@")
    return f"{name[:1]}***@{domain}" if domain else "***"