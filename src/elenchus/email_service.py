"""
email_service.py — outbound email abstraction.

Provides an `EmailService` interface with two implementations:
- `ConsoleEmailService` (default) — logs emails to stdout. Used in
  development and in production deployments that don't have SMTP
  configured yet. Tokens are still functional; they're just delivered
  out-of-band (the operator copies them from the log).
- `SMTPEmailService` — sends via SMTP. Used in production with a
  configured mailserver or transactional-email provider.

The backend is selected at module-load time from the EMAIL_BACKEND
env var (`console` default; `smtp` to enable SMTP). SMTP configuration
comes from `SMTP_HOST`, `SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD`,
`SMTP_FROM` env vars.

Phase A scope: the abstraction and the console backend. The SMTP
backend ships as a minimal implementation; the alerting subsystem
in Phase C will share this infrastructure and may add a
transactional-provider backend (Postmark / SendGrid).
"""

from __future__ import annotations

import logging
import os
import smtplib
from email.message import EmailMessage
from typing import Protocol

from . import link_codes

logger = logging.getLogger(__name__)


class EmailService(Protocol):
    """Minimal email-sending interface. Implementations send a single
    plaintext message; HTML support can be added later if needed."""

    def send(self, to: str, subject: str, body: str) -> None: ...


class ConsoleEmailService:
    """Prints emails to the application log. Used for development and
    for the Phase A pilot deployment where ADSA doesn't yet have an
    institutional SMTP relay configured."""

    def send(self, to: str, subject: str, body: str) -> None:
        logger.info(
            "[CONSOLE EMAIL]\n  To: %s\n  Subject: %s\n  Body:\n%s",
            to,
            subject,
            _indent(body, "    "),
        )


class SMTPEmailService:
    """Sends via the configured SMTP relay. Reads SMTP_HOST, SMTP_PORT,
    SMTP_USER, SMTP_PASSWORD, SMTP_FROM from env at instance time so
    operators can update them without code changes."""

    def __init__(self) -> None:
        self.host = os.environ.get("SMTP_HOST", "localhost")
        self.port = int(os.environ.get("SMTP_PORT", "587"))
        self.user = os.environ.get("SMTP_USER")
        self.password = os.environ.get("SMTP_PASSWORD")
        self.sender = os.environ.get("SMTP_FROM", "elenchus@localhost")
        self.use_tls = os.environ.get("SMTP_USE_TLS", "true").lower() != "false"

    def send(self, to: str, subject: str, body: str) -> None:
        msg = EmailMessage()
        msg["From"] = self.sender
        msg["To"] = to
        msg["Subject"] = subject
        msg.set_content(body)

        with smtplib.SMTP(self.host, self.port) as smtp:
            if self.use_tls:
                smtp.starttls()
            if self.user and self.password:
                smtp.login(self.user, self.password)
            smtp.send_message(msg)
        logger.info("Sent email via SMTP to %s (subject=%r)", to, subject)


# ─── Backend selection ────────────────────────────────────────────────


def _build_service() -> EmailService:
    backend = os.environ.get("EMAIL_BACKEND", "console").lower()
    if backend == "smtp":
        logger.info("EmailService: SMTP backend")
        return SMTPEmailService()
    if backend != "console":
        logger.warning("Unknown EMAIL_BACKEND=%r; falling back to console", backend)
    logger.info("EmailService: console backend")
    return ConsoleEmailService()


_service: EmailService | None = None


def get_email_service() -> EmailService:
    """Return the process-wide EmailService. Lazily initialized so
    importing this module doesn't fail when SMTP env vars are absent."""
    global _service
    if _service is None:
        _service = _build_service()
    return _service


def set_email_service(service: EmailService) -> None:
    """Override the email service. Used by tests to substitute a
    capturing fake."""
    global _service
    _service = service


# ─── Delivery: never fail silently ────────────────────────────────────
#
# Every message goes through `deliver`. A send that fails used to be
# logged and swallowed by its caller — and the person running the
# platform has no access to the log, so an invitation that bounced
# (an unverified recipient in a sandboxed Amazon SES account, a rotated
# SMTP password) looked exactly like one that arrived. Now the outcome
# of the last attempt is kept for the System tab, and a failure raises
# an alert, which the dashboard stores and shows.

_last_delivery: dict | None = None


def _explain(error: str) -> str:
    """A sentence for the commonest causes, in the admin's terms."""
    lowered = error.lower()
    if "not verified" in lowered or "message rejected" in lowered:
        return (
            "The mail provider refused the recipient. With Amazon SES this means the "
            "account is still in its sandbox, which only delivers to addresses that "
            "have been verified — request production access for SES, or verify this "
            "address. Until then, copy links from the dashboard and send them yourself."
        )
    if "authentication" in lowered or "535" in error or "credentials" in lowered:
        return "The mail server rejected the platform's SMTP user name or password."
    if "timed out" in lowered or "connection" in lowered or "name or service" in lowered:
        return "The platform could not reach the mail server."
    return "The mail server did not accept the message."


def delivery_status() -> dict | None:
    """The outcome of the most recent send since the server started, or
    None if nothing has been sent: `{ok, at_utc, recipient, subject,
    error, explanation, backend}`. `backend` is 'console' when the
    message only went to the server log — ok, but not sent."""
    return dict(_last_delivery) if _last_delivery else None


def deliver(recipient: str, subject: str, body: str) -> None:
    """Send one message through the configured backend, recording the
    outcome. Re-raises on failure, so callers keep deciding what a
    failed email means for them — but the failure is no longer theirs
    alone to notice."""
    global _last_delivery
    from datetime import UTC, datetime

    at = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        get_email_service().send(recipient, subject, body)
    except Exception as e:
        error = f"{type(e).__name__}: {e}"[:400]
        _last_delivery = {
            "ok": False,
            "backend": active_backend(),
            "at_utc": at,
            "recipient": recipient,
            "subject": subject,
            "error": error,
            "explanation": _explain(error),
        }
        logger.error("Email to %s failed (subject=%r): %s", recipient, subject, error)
        try:
            from . import alerting  # late: alerting imports this module lazily too

            alerting.dispatch(
                alerting.Alert(
                    severity=alerting.Severity.HIGH,
                    category="email.send_failed",
                    subject=f"An email to {recipient} could not be sent — “{subject}”",
                    body=_explain(error),
                    metadata={"recipient": recipient, "subject": subject, "error": error},
                )
            )
        except Exception:
            logger.exception("Could not raise the email-failure alert")
        raise
    _last_delivery = {
        "ok": True,
        "backend": active_backend(),
        "at_utc": at,
        "recipient": recipient,
        "subject": subject,
        "error": "",
        "explanation": "",
    }


# ─── Template functions ───────────────────────────────────────────────


def send_invite_email(token: str, recipient: str, role: str, base_url: str = "") -> None:
    """Send an invite email. `base_url` should be the deployment's
    public URL (e.g. `https://elenchus.example.com`); the recipient
    follows the link to complete signup."""
    # The app is a single-page app served at "/"; it reads the code after
    # the `#` (link_codes.py) and shows the signup form. (There is no
    # separate /signup route.)
    link = link_codes.link(base_url, "token", token)
    body = (
        f"You have been invited to Elenchus as a {role}.\n\n"
        f"Click here to create your account:\n  {link}\n\n"
        f"If you weren't expecting this invitation, ignore this email.\n"
    )
    deliver(recipient, "Your Elenchus invitation", body)


def send_magic_link_email(token: str, recipient: str, base_url: str = "") -> None:
    """Send a magic-link login email. The page signs the person in when it
    is opened, not the address: a mail scanner that follows the link does
    not use it up."""
    link = link_codes.link(base_url, "login", token)
    body = (
        "Click here to log in to Elenchus:\n"
        f"  {link}\n\n"
        "This link is valid for 20 minutes and can be used once.\n"
        "If you didn't request this, ignore this email.\n"
    )
    deliver(recipient, "Your Elenchus login link", body)


def send_password_reset_email(token: str, recipient: str, base_url: str = "") -> None:
    """Send a password-reset email with a one-time link."""
    link = link_codes.link(base_url, "reset", token)
    body = (
        "We received a request to reset your Elenchus password.\n\n"
        "Click here to choose a new password:\n"
        f"  {link}\n\n"
        "This link can be used once and expires soon.\n"
        "If you didn't request this, ignore this email — your password "
        "won't change.\n"
    )
    deliver(recipient, "Reset your Elenchus password", body)


def active_backend() -> str:
    """Name of the configured email backend ('console' or 'smtp'). Lets the
    admin UI tell whether a reset link was actually emailed or just logged."""
    return os.environ.get("EMAIL_BACKEND", "console").lower()


def send_password_changed_notification(recipient: str) -> None:
    """Notify an actor that their password has changed."""
    body = (
        "The password on your Elenchus account was just changed.\n\n"
        "If you did not make this change, contact the administrator immediately.\n"
    )
    deliver(recipient, "Your Elenchus password was changed", body)


# ─── Internal helpers ─────────────────────────────────────────────────


def _indent(text: str, prefix: str) -> str:
    return "\n".join(prefix + line for line in text.splitlines())
