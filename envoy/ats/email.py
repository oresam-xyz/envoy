"""
EmailATSAdapter — apply to jobs that expose a recruiter email address.

When a job's apply_url is a mailto: link (or the listing body contains a
recruiter email), this adapter composes and sends the application email via
GmailClient (can_auto_submit = True) when auto-submit is enabled.

The From address uses the +app{id} alias so email monitor can link replies
to the application automatically.  If GmailClient is not configured, submit()
returns ApplicationResult(success=False) — the application stays at
awaiting_approval for manual sending.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urlparse
from typing import TYPE_CHECKING

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec

if TYPE_CHECKING:
    from envoy.email.gmail_client import GmailClient

logger = logging.getLogger("envoy.ats.email")

_PLAIN_EMAIL_RE = re.compile(r'^[\w.+-]+@[\w-]+(\.[\w-]+)+$', re.IGNORECASE)


def _extract_email(apply_url: str) -> str:
    """Extract the recipient address from a mailto: URL or plain email string."""
    url = apply_url.strip()
    if url.lower().startswith("mailto:"):
        return urlparse(url).path.strip()
    return url


class EmailATSAdapter(ATSAdapter):
    """ATS adapter for recruiter-email apply paths."""

    can_auto_submit = True

    def __init__(
        self,
        gmail_client: "GmailClient | None" = None,
        candidate_email: str | None = None,  # unused — sender derived from get_profile()
    ) -> None:
        self._gmail = gmail_client
        self._sender_email: str | None = None  # cached after first get_profile() call

    def detect(self, apply_url: str) -> bool:
        """Return True for mailto: URLs or plain email addresses."""
        url = apply_url.strip()
        return url.lower().startswith("mailto:") or bool(_PLAIN_EMAIL_RE.match(url))

    def get_form(self, job: dict) -> FormSpec:
        """Return a synthetic FormSpec — no network call needed."""
        return FormSpec(
            job_id=int(job.get("id", 0)),
            ats_type="email",
            board_token=None,
            questions=[],
            content_type="cover_letter",
        )

    def _get_sender_email(self) -> str | None:
        """Return the authenticated Gmail address, caching after the first call."""
        if self._sender_email is None and self._gmail is not None:
            try:
                profile = self._gmail.get_profile()
                self._sender_email = profile.get("emailAddress")
            except Exception:
                pass
        return self._sender_email

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Send the application email via GmailClient."""
        if self._gmail is None:
            return ApplicationResult(
                success=False,
                notes="GmailClient not configured — send manually from job inbox",
                adapter="email",
            )

        recipient = _extract_email(job.get("apply_url", ""))
        if not recipient:
            return ApplicationResult(
                success=False,
                notes="No recipient email address",
                adapter="email",
            )

        title = job.get("title") or "Position"
        company = job.get("company_name") or job.get("company") or ""
        subject = f"Application for {title} at {company}" if company else f"Application for {title}"

        # Build +app{id} alias so email monitor links employer replies
        from_address: str | None = None
        sender = self._get_sender_email()
        if filled_form.app_id and sender:
            from envoy.email.monitor import _app_alias_tag
            user, _, domain = sender.partition("@")
            if user and domain:
                from_address = f"{user}+{_app_alias_tag(filled_form.app_id)}@{domain}"

        body = filled_form.cover_letter or (
            f"Please find my application for {title} attached."
        )

        try:
            msg_id, _ = self._gmail.send_message(
                to=recipient,
                subject=subject,
                body=body,
                from_address=from_address,
                resume_path=filled_form.resume_path or None,
                attachment_filename=filled_form.attachment_filename,
            )
            logger.info(
                "EmailATSAdapter: sent application to %s (msg_id=%s)",
                recipient,
                msg_id,
                extra={"phase": "ats", "action": "submit", "job_id": job.get("id")},
            )
            return ApplicationResult(success=True, external_id=msg_id, adapter="email")
        except Exception as exc:
            logger.warning(
                "EmailATSAdapter: send_message failed: %s",
                exc,
                extra={"phase": "ats", "action": "submit_error", "job_id": job.get("id")},
            )
            return ApplicationResult(success=False, notes=str(exc), adapter="email")
