"""
EmailATSAdapter — apply to jobs that expose a recruiter email address.

When a job's apply_url is a mailto: link (or the listing body contains a
recruiter email), this adapter composes and sends an application email via
Gmail instead of launching browser ATS automation.

The From address uses a hashed alias scheme so Phase 5b Gmail monitoring
can link employer replies back to the application automatically.
"""

from __future__ import annotations

import logging
import re
from urllib.parse import urlparse

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec

logger = logging.getLogger("envoy.ats.email")

_PLAIN_EMAIL_RE = re.compile(r'^[\w.+-]+@[\w-]+(\.[\w-]+)+$', re.IGNORECASE)


def _extract_email(apply_url: str) -> str:
    """Extract the recipient address from a mailto: URL or plain email string.

    Handles:
      mailto:foo@bar.com            → foo@bar.com
      mailto:foo@bar.com?subject=X  → foo@bar.com
      foo@bar.com                   → foo@bar.com  (plain address)
    """
    url = apply_url.strip()
    if url.lower().startswith("mailto:"):
        return urlparse(url).path.strip()
    return url  # already a plain email address


class EmailATSAdapter(ATSAdapter):
    """ATS adapter for recruiter-email apply paths.

    Detects mailto: apply URLs and sends a composed email (cover letter +
    CV attachment) via GmailClient instead of filling a web form.
    """

    def __init__(self, gmail_client) -> None:
        # gmail_client: GmailClient | None
        # If None, submit() returns ApplicationResult(success=False) with a
        # clear message rather than raising.
        self._gmail = gmail_client
        self._sender_email: str | None = None  # cached from get_profile()

    # ------------------------------------------------------------------
    # ATSAdapter interface
    # ------------------------------------------------------------------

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
        )

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Compose and send the application email.

        Uses filled_form.cover_letter as the body and filled_form.resume_path
        as an attachment. The From address is the candidate's +app{id} alias
        when app_id is available.
        """
        if self._gmail is None:
            return ApplicationResult(
                success=False,
                adapter="email",
                external_id=None,
                notes="Gmail client not configured — cannot send email application",
            )

        to = _extract_email(job.get("apply_url", ""))
        if not to or "@" not in to:
            return ApplicationResult(
                success=False,
                adapter="email",
                external_id=None,
                notes=f"Could not extract valid email from apply_url={job.get('apply_url')!r}",
            )

        title = job.get("title", "the role")
        company = job.get("company_name") or job.get("company", "your company")
        subject = f"Application for {title} at {company}"

        body = filled_form.cover_letter or (
            f"Dear Hiring Team,\n\n"
            f"Please find my application for the {title} position attached.\n\n"
            f"I look forward to hearing from you.\n\nKind regards"
        )

        from_address = self._get_sender_alias(filled_form.app_id)
        resume_path = filled_form.resume_path or None

        try:
            msg_id = self._gmail.send_message(
                to=to,
                subject=subject,
                body=body,
                from_address=from_address,
                resume_path=resume_path,
                attachment_filename=filled_form.attachment_filename,
            )
        except Exception as exc:
            logger.error(
                "Email send failed for job_id=%s: %s",
                job.get("id"),
                exc,
                exc_info=True,
            )
            return ApplicationResult(
                success=False,
                adapter="email",
                external_id=None,
                notes=str(exc),
            )

        return ApplicationResult(
            success=True,
            adapter="email",
            external_id=msg_id,
            notes=f"Email sent to {to}",
        )

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _get_sender_alias(self, app_id: int | None) -> str | None:
        """Build a hashed From alias from the authenticated Gmail account.

        Returns None if app_id is absent or the profile call fails — the email
        is then sent from the default account address.
        """
        if app_id is None or self._gmail is None:
            return None
        try:
            if self._sender_email is None:
                profile = self._gmail.get_profile()
                self._sender_email = profile.get("emailAddress", "")
            if not self._sender_email or "@" not in self._sender_email:
                return None
            from envoy.email.monitor import _app_alias_tag
            user, _, domain = self._sender_email.partition("@")
            return f"{user}+{_app_alias_tag(app_id)}@{domain}"
        except Exception:
            logger.warning(
                "Could not derive +alias from Gmail profile", exc_info=True
            )
            return None
