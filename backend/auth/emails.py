"""Transactional mail for login flows (spec section 9.2).

AGD_EMAIL_PROVIDER = none | smtp | resend. `none` reports delivery unavailable.
Bodies are plain text; the link is the whole message.
"""

from __future__ import annotations

import asyncio
import logging
import smtplib
from email.message import EmailMessage
from typing import Any

import httpx

from backend.config import resolve_ref, settings

logger = logging.getLogger(__name__)

RESEND_URL = "https://api.resend.com/emails"


def provider() -> str:
    p = (settings.agd_email_provider or "none").strip().lower()
    return p if p in ("none", "smtp", "resend") else "none"


def public_url() -> str:
    return (settings.agd_public_url or "").strip().rstrip("/")


def link(path: str) -> str:
    """Absolute link when AGD_PUBLIC_URL is set, else the path (the operator pastes the host)."""
    return f"{public_url()}{path}" if public_url() else path


async def send(to: str, subject: str, body: str) -> bool:
    """Deliver one message. Returns True when a provider accepted it."""
    p = provider()
    if p == "none":
        logger.info("email delivery skipped: no provider configured")
        return False
    try:
        if p == "smtp":
            await asyncio.to_thread(_send_smtp, to, subject, body)
        else:
            await _send_resend(to, subject, body)
    except Exception as e:
        logger.error("email delivery via %s failed (%s)", p, type(e).__name__)
        return False
    return True


def _send_smtp(to: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"] = settings.agd_email_from
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)
    host, port = settings.agd_smtp_host, int(settings.agd_smtp_port)
    user = settings.agd_smtp_user
    password = resolve_ref(settings.agd_smtp_password) if settings.agd_smtp_password else ""
    with smtplib.SMTP(host, port, timeout=15) as smtp:
        if settings.agd_smtp_starttls:
            smtp.starttls()
        if user:
            smtp.login(user, password)
        smtp.send_message(msg)


async def _send_resend(to: str, subject: str, body: str) -> None:
    key = resolve_ref(settings.agd_resend_api_key) if settings.agd_resend_api_key else ""
    if not key:
        raise RuntimeError("AGD_RESEND_API_KEY is not set")
    payload: dict[str, Any] = {"from": settings.agd_email_from, "to": [to], "subject": subject, "text": body}
    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.post(RESEND_URL, json=payload, headers={"Authorization": f"Bearer {key}"})
        resp.raise_for_status()


# ── templates ─────────────────────────────────────────────────────────────────

PRODUCT = "n8n Agency"


def t_verify(url: str) -> tuple[str, str]:
    return (
        f"{PRODUCT}: confirm your email",
        f"Confirm this address to finish signing up:\n\n{url}\n\nThe link is valid for 1 hour.",
    )


def t_signup_exists(reset_url: str) -> tuple[str, str]:
    return (
        f"{PRODUCT}: you already have an account",
        "Someone tried to sign up with this address, which already has an account. Sign in instead, "
        f"or reset your password:\n\n{reset_url}\n\nIf this was not you, ignore this message.",
    )


def t_reset(url: str) -> tuple[str, str]:
    return (
        f"{PRODUCT}: reset your password",
        f"Someone asked to reset the password for this address. If that was you, open:\n\n{url}\n\n"
        "The link is valid for 1 hour and works once. If it was not you, ignore this message.",
    )


def t_reset_sso(org: str) -> tuple[str, str]:
    return (
        f"{PRODUCT}: sign in with SSO",
        f"Your organization {org} requires single sign-on. Password reset does not apply; "
        "sign in through your identity provider.",
    )


def t_invite(url: str, org: str, inviter: str) -> tuple[str, str]:
    return (
        f"{PRODUCT}: you are invited to {org}",
        f"{inviter} invited you to {org}. Accept here:\n\n{url}\n\nThe link is valid for 7 days.",
    )


def t_email_change_new(url: str) -> tuple[str, str]:
    return (
        f"{PRODUCT}: confirm your new email",
        f"Confirm this as your new sign-in address:\n\n{url}\n\nValid for 1 hour.",
    )


def t_email_change_old(new_email: str, cancel_url: str) -> tuple[str, str]:
    return (
        f"{PRODUCT}: email change requested",
        f"A request was made to change your sign-in address to {new_email}. "
        f"If that was not you, cancel it within 24 hours:\n\n{cancel_url}",
    )


def t_security(event: str) -> tuple[str, str]:
    return (
        f"{PRODUCT}: security notice",
        f"{event}\n\nIf this was not you, change your password and review your sessions.",
    )
