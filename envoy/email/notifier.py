"""Discord notification helper — Phase 5c.

Sends a best-effort Discord webhook message when a notable email is received.
Rejections and automated_acks are silent. All errors are swallowed and logged.
"""

from __future__ import annotations

import json
import logging
import urllib.request
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    pass

logger = logging.getLogger("envoy.email.notifier")

# Categories to fire a notification for, and their display metadata.
# category -> (emoji, label, mention_here)
_NOTIFY_MAP: dict[str, tuple[str, str, bool]] = {
    "interview_invite":   ("📅", "Interview Invite",   False),
    "offer":              ("🎉", "Job Offer",           True),
    "assessment":         ("📝", "Assessment",         False),
    "follow_up_needed":   ("❗", "Follow-up Needed",   False),
    "unknown":            ("❓", "Unknown Email",      False),
    # OfferZen visibility events
    "offerzen_reapplied": ("🔄", "OfferZen Reapplied", False),
    "offerzen_live":      ("✅", "OfferZen Live",       False),
    "offerzen_cooldown":  ("⏳", "OfferZen Cooldown",   False),
    # Application runner — no ATS adapter matched apply_url
    "unknown_ats":        ("🔧", "Unknown ATS",         False),
    # Review queue — item needs candidate attention before sending
    "review_needed":      ("👀", "Review Needed",       False),
    # PeoplePerHour — high-score project match discovered
    "pph_match":          ("💼", "PPH Match",            False),
    # Application runner — persistent Chrome session expired for a board
    "session_expired":    ("🔑", "Session Expired",      False),
    # Application runner — auto-submit completed successfully
    "submitted":          ("✈️", "Application Submitted", False),
    # Application runner — ATS blocked during submission
    "ats_blocked":        ("🚫", "ATS Blocked",           False),
    # Application runner — adapter.submit() returned success=False or raised
    "submit_failed":      ("❌", "Submit Failed",         False),
    # Application runner — platform temporarily unavailable
    "submit_maintenance": ("🔧", "Platform Maintenance",  False),
    # Phase 11a — inbound recruiter outreach tiers
    "inbound_referred":    ("🎯", "Inbound — Referred",     True),
    "inbound_high_intent": ("📨", "Inbound — High Intent",  False),
    "inbound_low_intent":  ("📬", "Inbound — Low Intent",   False),
    # inbound_speculative is intentionally omitted — silent (too noisy)
    "bounced":             ("📭", "Bounce — Delivery Failed", False),
}

# Silent categories — never post
_SILENT = {"rejection", "automated_ack", "job_alert"}


class DiscordNotifier:
    """Posts a Discord webhook message for notable email categories."""

    def __init__(self, webhook_url: str | None) -> None:
        self._webhook_url = webhook_url

    def notify(
        self,
        category: str,
        subject: str,
        job_title: str,
        company: str,
    ) -> None:
        """Post a message to Discord. Never raises — all errors are swallowed."""
        if not self._webhook_url:
            return
        if category in _SILENT:
            return

        meta = _NOTIFY_MAP.get(category)
        if meta is None:
            return

        emoji, label, mention_here = meta
        prefix = "@here " if mention_here else ""
        content = f"{prefix}{emoji} **{label}** — {job_title} @ {company}\n> {subject}"

        payload = json.dumps({"content": content}).encode()
        try:
            req = urllib.request.Request(
                self._webhook_url,
                data=payload,
                headers={
                    "Content-Type": "application/json",
                    "User-Agent": "JobAgent/1.0",
                },
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=10):
                pass
        except Exception as exc:
            logger.warning(
                "Discord notification failed: %s",
                exc,
                extra={"phase": "email_notifier", "category": category},
            )
