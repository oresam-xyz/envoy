"""
Email monitor — Phase 5a/5b/5c: Gmail infrastructure + email classification + notifications.

Polls the candidate's Gmail inbox for employer responses, links them to
application records via a hashed alias scheme, classifies them, persists them
to email_log, and fires Discord notifications for notable emails.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
from email.utils import parseaddr, parsedate_to_datetime
from datetime import timezone
from typing import TYPE_CHECKING

from envoy.calendar.client import CalendarClientError, GoogleCalendarClient
from envoy.calendar.scheduling_advisor import SchedulingAdvisor
from envoy.email.classifier import EmailClassifier
from envoy.email.gmail_client import GmailClient, GmailClientError
from envoy.email.inbound_parser import InboundOutreachParser, extract_document_text
from envoy.email.notifier import DiscordNotifier
from envoy.discovery.dedup import compute_dedup_hash
from envoy.email.outreach_reply_drafter import OutreachReplyDrafter
from envoy.email.collaboration_reply_drafter import CollaborationReplyDrafter

if TYPE_CHECKING:
    from envoy.config import AppConfig
    from envoy.credentials.store import CredentialsStore
    from envoy.database.tracker import DatabaseTracker
    from envoy.discovery.handler import DiscoveryHandler
    from envoy.email.adapters.base import BaseJobAlertAdapter
    from envoy.llm.client import LLMClient

logger = logging.getLogger("envoy.email.monitor")


class EmailMonitorError(Exception):
    pass


def _app_alias_tag(app_id: int) -> str:
    """Return the 8-char hex alias tag for an application id.

    Used to construct +{tag}@ Gmail aliases that are indistinguishable from
    normal aliases. Deterministic — the monitor reverses it by hashing all
    known app_ids.
    """
    return hashlib.sha256(str(app_id).encode()).hexdigest()[:8]


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


def _is_gmail_address(address: str) -> bool:
    return address.lower().endswith(("@gmail.com", "@googlemail.com"))


_BOUNCE_SENDER_PREFIXES = ("mailer-daemon@", "postmaster@")
_BOUNCE_SUBJECT_KEYWORDS = (
    "delivery incomplete",
    "delivery status notification",
    "mail delivery failed",
    "mail delivery failure",
    "undeliverable",
    "failure notice",
    "returned mail",
)


def _is_bounce_notification(parsed: dict) -> bool:
    """Return True if this email is a delivery failure / bounce notification."""
    _, sender_email = parseaddr(parsed.get("sender") or "")
    sender_lower = sender_email.lower()
    if any(sender_lower.startswith(p) for p in _BOUNCE_SENDER_PREFIXES):
        return True
    subject_lower = (parsed.get("subject") or "").lower()
    return any(kw in subject_lower for kw in _BOUNCE_SUBJECT_KEYWORDS)


def _extract_body(payload: dict) -> str:
    """Walk the MIME tree and return the first usable text body (tags stripped for HTML parts)."""
    mime_type = payload.get("mimeType", "")

    if mime_type == "text/plain":
        data = (payload.get("body") or {}).get("data", "")
        if data:
            return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")

    if mime_type.startswith("multipart/"):
        for part in payload.get("parts", []):
            result = _extract_body(part)
            if result:
                return result

    if mime_type == "text/html":
        data = (payload.get("body") or {}).get("data", "")
        if data:
            html = base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
            return re.sub(r"<[^>]+>", " ", html)

    return ""


def _extract_html_body(payload: dict) -> str:
    """Walk the MIME tree and return the raw HTML body (tags preserved).

    Used by alert adapters whose regex patterns require HTML structure.
    Returns empty string if no HTML part exists.
    """
    mime_type = payload.get("mimeType", "")

    if mime_type == "text/html":
        data = (payload.get("body") or {}).get("data", "")
        if data:
            return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")

    if mime_type.startswith("multipart/"):
        for part in payload.get("parts", []):
            result = _extract_html_body(part)
            if result:
                return result

    return ""


def _extract_ical_part(payload: dict) -> str | None:
    """Walk the MIME tree and return the first text/calendar payload, or None."""
    mime_type = payload.get("mimeType", "")
    if mime_type.startswith("text/calendar"):
        data = (payload.get("body") or {}).get("data", "")
        if data:
            return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")
    if mime_type.startswith("multipart/"):
        for part in payload.get("parts", []):
            result = _extract_ical_part(part)
            if result:
                return result
    return None


def _find_ical_attachment_id(payload: dict) -> str | None:
    """Walk the MIME tree and return the attachmentId of a text/calendar part
    whose body content was externalized by Gmail (no inline data field)."""
    mime_type = payload.get("mimeType", "")
    if mime_type.startswith("text/calendar"):
        body = payload.get("body") or {}
        if not body.get("data") and body.get("attachmentId"):
            return body["attachmentId"]
    if mime_type.startswith("multipart/"):
        for part in payload.get("parts", []):
            result = _find_ical_attachment_id(part)
            if result:
                return result
    return None


def _parse_ical_field(ical: str, key: str) -> str | None:
    """Extract a raw value for a key from iCalendar text (handles parameters)."""
    for line in ical.splitlines():
        if line.startswith(key + ":") or line.startswith(key + ";"):
            return line.split(":", 1)[-1].strip()
    return None


def _parse_ical_datetime(ical: str, key: str) -> "datetime | None":
    """Parse DTSTART or DTEND from iCal text to a timezone-aware datetime."""
    from datetime import datetime, timezone as dt_tz
    raw = _parse_ical_field(ical, key)
    if not raw:
        return None
    raw = raw.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        if "T" in raw:
            if "+" in raw or raw[-6] in ("+", "-"):
                return datetime.fromisoformat(raw)
            dt = datetime.strptime(raw[:15], "%Y%m%dT%H%M%S")
            return dt.replace(tzinfo=dt_tz.utc)
        d = datetime.strptime(raw[:8], "%Y%m%d")
        return d.replace(tzinfo=dt_tz.utc)
    except Exception:
        return None


def _parse_message(raw: dict) -> dict:
    """Extract structured fields from a raw Gmail API message dict."""
    headers = {
        h["name"].lower(): h["value"]
        for h in raw.get("payload", {}).get("headers", [])
    }

    received_at_raw = headers.get("date", "")
    try:
        dt = parsedate_to_datetime(received_at_raw)
        received_at = dt.astimezone(timezone.utc).isoformat()
    except Exception:
        received_at = received_at_raw

    payload = raw.get("payload", {})
    ical_text = _extract_ical_part(payload)
    return {
        "message_id": raw["id"],
        "thread_id": raw.get("threadId", ""),
        "sender": headers.get("from", ""),
        "to": headers.get("to", ""),
        "subject": headers.get("subject", ""),
        "received_at": received_at,
        "body": _extract_body(payload),
        "html_body": _extract_html_body(payload),
        "ical_data": ical_text,
        "ical_attachment_id": _find_ical_attachment_id(payload) if not ical_text else None,
    }


# ---------------------------------------------------------------------------
# EmailMonitor
# ---------------------------------------------------------------------------


class EmailMonitor:
    """Polls a Gmail inbox and links messages to application records."""

    def __init__(
        self,
        db: DatabaseTracker,
        credentials_store: CredentialsStore,
        candidate_email: str,
        llm_client: "LLMClient | None" = None,
        discovery_handler: "DiscoveryHandler | None" = None,
        config: "AppConfig | None" = None,
    ) -> None:
        if not _is_gmail_address(candidate_email):
            raise EmailMonitorError(
                f"EmailMonitor requires a Gmail address; got: {candidate_email!r}"
            )

        keys = ("gmail_client_id", "gmail_client_secret", "gmail_refresh_token")
        values = {k: credentials_store.get(k) for k in keys}
        missing = [k for k, v in values.items() if not v]
        if missing:
            raise EmailMonitorError(
                f"Missing Gmail credentials: {', '.join(missing)}"
            )

        try:
            self._client = GmailClient(
                client_id=values["gmail_client_id"],
                client_secret=values["gmail_client_secret"],
                refresh_token=values["gmail_refresh_token"],
            )
        except GmailClientError as exc:
            raise EmailMonitorError(str(exc)) from exc

        self._db = db
        self._candidate_email = candidate_email

        _threshold = config.email.classifier_confidence_threshold if config else 0.7
        _llm_fallback = config.email.classifier_llm_fallback if config else True
        self._classifier = EmailClassifier(
            llm_client,
            confidence_threshold=_threshold,
            llm_fallback=_llm_fallback,
        )
        self._notifier = DiscordNotifier(credentials_store.get("discord_webhook_url"))
        self._discovery_handler = discovery_handler
        self._inbound_parser = InboundOutreachParser(llm_client)

        # Google Calendar for interview scheduling (optional — degrades gracefully)
        self._calendar_client: GoogleCalendarClient | None = None
        self._scheduling_advisor: SchedulingAdvisor | None = None
        try:
            cal_client = GoogleCalendarClient(
                client_id=values["gmail_client_id"],
                client_secret=values["gmail_client_secret"],
                refresh_token=values["gmail_refresh_token"],
            )
            self._calendar_client = cal_client
            self._scheduling_advisor = SchedulingAdvisor(
                cal_client,
                config.scheduling if config else None,
            )
        except CalendarClientError as exc:
            logger.warning(
                "Calendar client unavailable — scheduling and invite acceptance disabled: %s",
                exc,
                extra={"phase": "email_monitor", "action": "calendar_init"},
            )

        self._outreach_reply_drafter = OutreachReplyDrafter(
            llm_client, db, scheduling_advisor=self._scheduling_advisor
        )
        self._collaboration_reply_drafter = CollaborationReplyDrafter(
            llm_client, db, scheduling_advisor=self._scheduling_advisor
        )

        # Trigger @register_alert side-effects and load registered adapters
        import envoy.email.adapters  # noqa: F401
        from envoy.email.adapters.base import get_alert_adapters
        _enabled_adapters: dict[str, bool] | None = None
        if config is not None:
            _enabled_adapters = {
                "careerjunction_alert":    config.email.alert_adapters_careerjunction_alert,
                "executiveplacements_alert": config.email.alert_adapters_executiveplacements_alert,
                "fiverr_alert":            config.email.alert_adapters_fiverr_alert,
                "freelancer_alert":        config.email.alert_adapters_freelancer_alert,
                "twine_alert":             config.email.alert_adapters_twine_alert,
                "generic_alert":           config.email.alert_adapters_generic_alert,
            }
        self._alert_adapters: list[BaseJobAlertAdapter] = get_alert_adapters(_enabled_adapters)
        for _adapter in self._alert_adapters:
            _adapter.set_llm_client(llm_client)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def poll(self) -> list[dict]:
        """Fetch and process new inbox messages since the last poll.

        Uses the Gmail History API keyed on a stored historyId cursor — completely
        independent of read/unread state. The user can read emails in Gmail without
        breaking the monitor.

        On the very first call (no stored cursor) the current historyId is seeded
        and no messages are processed — subsequent polls catch everything from that
        point forward.
        """
        from envoy.email.gmail_client import GmailClientError

        history_id = self._db.get_settings().get("email.gmail_history_id")

        if not history_id:
            # First run — seed the cursor and return; process nothing retroactively
            current = self._client.get_current_history_id()
            self._db.set_setting("email.gmail_history_id", current)
            logger.info(
                "Gmail history cursor seeded at %s — will pick up new messages from next poll",
                current,
                extra={"phase": "email_monitor", "action": "seed_history_id"},
            )
            return []

        try:
            message_ids, new_history_id = self._client.list_message_ids_since(history_id)
        except GmailClientError as exc:
            # historyId may have expired (Gmail purges after ~30 days of inactivity)
            logger.warning(
                "History cursor stale (%s) — reseeding: %s",
                history_id,
                exc,
                extra={"phase": "email_monitor", "action": "history_expired"},
            )
            current = self._client.get_current_history_id()
            self._db.set_setting("email.gmail_history_id", current)
            return []

        results: list[dict] = []
        for msg_id in message_ids:
            try:
                result = self._process_message(msg_id)
                if result is not None:
                    results.append(result)
            except Exception:
                logger.exception(
                    "Failed to process message",
                    extra={"phase": "email_monitor", "action": "process_message", "message_id": msg_id},
                )

        # Advance cursor even if some messages failed — avoids reprocessing on next poll
        self._db.set_setting("email.gmail_history_id", new_history_id)
        return results

    def classify(self, email: dict) -> tuple[str, float]:
        """Classify an email dict. Returns (category, confidence). Never raises."""
        return self._classifier.classify(email)

    def notify(self, email: dict, category: str, job_title: str = "", company: str = "") -> None:
        """Fire a Discord notification for the given email category. Never raises."""
        self._notifier.notify(
            category=category,
            subject=email.get("subject", ""),
            job_title=job_title,
            company=company,
        )

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _process_message(self, message_id: str) -> dict | None:
        """Process a single message. Returns the email dict or None if already logged."""
        existing = self._db.get_email_log_by_message_id(message_id)
        if existing:
            return None  # Already processed (history API can return duplicates on reseed)

        raw = self._client.get_message(message_id)
        parsed = _parse_message(raw)
        # Fetch externalized ICS attachment if Gmail stored the calendar part server-side
        if not parsed.get("ical_data") and parsed.get("ical_attachment_id"):
            ical_bytes = self._client.fetch_attachment_bytes(message_id, parsed["ical_attachment_id"])
            if ical_bytes:
                parsed["ical_data"] = ical_bytes.decode("utf-8", errors="replace")
        app_id = self._link_application(parsed)

        email_log_id = self._db.log_email(
            message_id=message_id,
            app_id=app_id,
            received_at=parsed["received_at"],
            sender=parsed["sender"],
            subject=parsed["subject"],
            body_snippet=parsed["body"][:500],
            raw_json=json.dumps(raw),
        )

        # --- Phase 5e: job alert adapter check ---
        # Run before classification — alert emails are not recruiter outreach.
        for adapter in self._alert_adapters:
            if adapter.detect(parsed["sender"], parsed["subject"], parsed["body"]):
                _headers = {
                    "subject": parsed["subject"],
                    "received_at": parsed["received_at"],
                }
                # Pass raw HTML to parse_all() — alert adapter regexes require HTML
                # structure (tags, attributes). Fall back to stripped text if no HTML part.
                alert_body = parsed["html_body"] or parsed["body"]
                jobs = adapter.parse_all(headers=_headers, body=alert_body)
                if jobs:
                    if self._discovery_handler is not None:
                        self._discovery_handler.process(jobs, source=adapter.name)
                    self._db.update_email_log_category(message_id, "job_alert")
                    logger.info(
                        "Job alert email processed: %d job(s) (adapter=%s)",
                        len(jobs),
                        adapter.name,
                        extra={
                            "phase": "email_monitor",
                            "action": "job_alert",
                            "message_id": message_id,
                            "adapter": adapter.name,
                        },
                    )
                    return {**parsed, "application_id": None}
                # parse_all() returned [] — adapter handled it (spam/system suppression).
                # Don't fall through to the classifier; that would generate spurious
                # 0.00-confidence warnings for intentionally-suppressed platform emails.
                logger.info(
                    "Alert adapter %r handled email — suppressed (no jobs produced)",
                    adapter.name,
                    extra={
                        "phase": "email_monitor",
                        "action": "job_alert_suppressed",
                        "message_id": message_id,
                    },
                )
                self._db.update_email_log_category(message_id, "job_alert")
                return {**parsed, "application_id": None}

        # --- Bounce guard ---
        # Gmail delivery failure notifications (mailer-daemon, postmaster) arrive in
        # the same thread as the original sent outreach, so they would otherwise be
        # misidentified as genuine replies and trigger the reply drafter.  Detect and
        # short-circuit before the outreach reply guard.
        if app_id is None and _is_bounce_notification(parsed):
            outreach_row = (
                self._db.get_outreach_by_thread_id(parsed["thread_id"])
                if parsed.get("thread_id")
                else None
            )
            self._db.update_email_log_category(message_id, "bounced")
            if outreach_row is not None:
                outreach_id = dict(outreach_row)["id"]  # type: ignore[arg-type]
                company_name = dict(outreach_row).get("company_name") or ""
                contact_email = dict(outreach_row).get("contact_email") or ""
                self._db.update_outreach_status(outreach_id, "bounced")
                self._notifier.notify(
                    "bounced",
                    parsed.get("subject", ""),
                    contact_email,
                    company_name,
                )
                logger.info(
                    "Outreach bounce detected — marked bounced (outreach_id=%d, contact=%s)",
                    outreach_id, contact_email,
                    extra={"phase": "email_monitor", "action": "outreach_bounce"},
                )
            else:
                logger.info(
                    "Bounce notification received but no matching outreach found (thread=%s)",
                    parsed.get("thread_id"),
                    extra={"phase": "email_monitor", "action": "outreach_bounce"},
                )
            return {**parsed, "application_id": None}

        # --- Outreach reply guard ---
        # If the sender or thread matches a sent outreach_log entry, this is a reply
        # to cold email we initiated — NOT inbound recruiter outreach. Skip the
        # inbound classifier to prevent creating a phantom duplicate job record.
        # Thread-ID match catches replies from a different domain than we emailed
        # (e.g. sent to hn@company.com, received reply from david@company.co).
        # The drafter analyses the reply and queues a response for human approval.
        if app_id is None:
            _, sender_email = parseaddr(parsed.get("sender") or "")
            outreach_row = (
                self._db.get_outreach_by_thread_id(parsed["thread_id"])
                if parsed.get("thread_id")
                else None
            ) or self._db.get_outreach_by_sender(sender_email.lower())
            # Skip messages sent by the candidate themselves (e.g. SENT-folder
            # entries that share a thread_id with an outreach_log row).
            if outreach_row is not None and sender_email.lower() == self._candidate_email.lower():
                outreach_row = None
            if outreach_row is not None:
                raw_meta = json.loads(outreach_row["raw_json"] or "{}")
                app_id = raw_meta.get("app_id")
                self._db.update_email_log_category(message_id, "outreach_reply")
                logger.info(
                    "Reply to outreach detected from %s (outreach_id=%d, app_id=%s)",
                    sender_email, outreach_row["id"], app_id,
                    extra={"phase": "email_monitor", "action": "outreach_reply"},
                )
                self._handle_outreach_reply(parsed, outreach_row)
                return {**parsed, "application_id": app_id}

        # --- Phase 11a + 5b: classify email ---
        # For unlinked emails (no matching application), run the inbound outreach
        # check FIRST — the main classifier is designed for application responses
        # and will misfit recruiter outreach into follow_up_needed/interview_invite.
        # Only fall through to the main classifier if inbound check says it's not
        # outreach (spam / unknown).
        if app_id is None:
            inbound_category = self._check_inbound_outreach(
                parsed, raw, email_log_id
            )
            if inbound_category == "inbound_outreach":
                self._db.update_email_log_category(message_id, "inbound_outreach")
                return {**parsed, "application_id": None}
            # Not inbound outreach — fall through to main classifier
            category, confidence = self._classifier.classify(parsed)
        else:
            # Linked email: main application-response classifier only
            category, confidence = self._classifier.classify(parsed)

        self._db.update_email_log_category(message_id, category)

        threshold = self._classifier._confidence_threshold
        if app_id is not None:
            if confidence >= threshold:
                self._db.update_application_email_status(
                    app_id=app_id,
                    gmail_thread_id=parsed["thread_id"] or None,
                    email_status=category,
                    last_email_at=parsed["received_at"],
                )
                self._advance_application_state(app_id, category)
            else:
                logger.warning(
                    "Low confidence classification (%.2f) — not updating application state",
                    confidence,
                    extra={
                        "phase": "email_monitor",
                        "action": "classify",
                        "category": category,
                        "message_id": message_id,
                    },
                )

        # Notify regardless of linkage — fires for interview_invite, offer, etc.
        # Linked emails get job context; unlinked get empty strings.
        if confidence >= threshold:
            title, company = (self._get_job_info(app_id) if app_id is not None else ("", ""))
            self._notifier.notify(category, parsed["subject"], title, company)

        return {**parsed, "application_id": app_id}

    # ------------------------------------------------------------------
    # Outreach reply handling
    # ------------------------------------------------------------------

    def _handle_outreach_reply(self, parsed: dict, outreach_row: object) -> None:
        """Draft a reply to a cold-outreach response and queue it for approval.

        Never raises — errors are logged and the monitor continues.
        """
        # Route collaboration outreach to its own handler
        if dict(outreach_row).get("source") == "collaboration":  # type: ignore[arg-type]
            self._handle_collaboration_reply(parsed, outreach_row)
            return

        # Scenario B: recruiter sent a Google Calendar invite — check + auto-accept
        ical_data = parsed.get("ical_data") or ""
        if ical_data and "METHOD:REQUEST" in ical_data.upper():
            self._handle_calendar_invite(parsed, outreach_row, ical_data)
            return

        outreach_meta = json.loads(dict(outreach_row).get("raw_json") or "{}")  # type: ignore[arg-type]
        slots_already_offered = bool(outreach_meta.get("scheduling_slots_sent"))

        try:
            payload = self._outreach_reply_drafter.process(
                parsed, outreach_row, slots_already_offered=slots_already_offered
            )
        except Exception as exc:
            logger.warning(
                "OutreachReplyDrafter raised unexpectedly: %s",
                exc,
                extra={"phase": "email_monitor", "action": "outreach_reply_draft"},
            )
            return

        if payload is None:
            # No response warranted (OOO, analysis failure) — mark replied and move on
            try:
                outreach_id = dict(outreach_row)["id"]  # type: ignore[arg-type]
                self._db.update_outreach_status(outreach_id, "replied")
            except Exception:
                pass
            return

        # Advance application state based on reply intent — both rejection and
        # interview requests are facts at receipt time, not on ack approval.
        _reply_category = (
            "rejection" if payload.get("is_rejection_ack") or payload.get("is_decline")
            else "interview_invite" if payload.get("analysis", {}).get("wants_to_schedule")
            else None
        )
        if _reply_category:
            try:
                raw_meta = json.loads(dict(outreach_row).get("raw_json") or "{}")  # type: ignore[arg-type]
                _app_id = raw_meta.get("app_id")
                if _app_id:
                    self._advance_application_state(_app_id, _reply_category)
            except Exception as exc:
                logger.warning(
                    "Failed to advance outreach application state (%s): %s",
                    _reply_category, exc,
                    extra={"phase": "email_monitor", "action": "outreach_reply_state"},
                )

        # If the reply redirects to a job URL and we're not declining, feed the
        # URL into the discovery pipeline so it gets scored and queued.
        if (
            payload.get("redirects_to_apply")
            and payload.get("job_url")
            and not payload.get("is_decline")
            and self._discovery_handler is not None
        ):
            self._queue_outreach_redirect_job(payload, outreach_row)

        try:
            outreach_row_dict = dict(outreach_row)  # type: ignore[arg-type]
            outreach_id = outreach_row_dict.get("id")

            # Auto-send path: when auto_submit_enabled is on, reply immediately
            # without queuing for human review.
            settings = self._db.get_settings()
            auto_submit = bool(settings.get("limits.auto_submit_enabled", False))

            if auto_submit and self._client is not None:
                try:
                    self._client.send_reply(
                        to=payload["to"],
                        subject=payload["subject"],
                        body=payload["body"],
                        thread_id=payload.get("thread_id") or "",
                        in_reply_to_message_id=payload.get("in_reply_to_message_id") or "",
                        resume_path=payload.get("resume_path"),
                    )
                    self._db.update_outreach_status(outreach_id, "replied")
                    if payload.get("scheduling_context"):
                        self._db.set_outreach_scheduling_offered(outreach_id)
                    logger.info(
                        "Outreach reply auto-sent to %s (outreach_id=%s)",
                        payload.get("to"), outreach_id,
                        extra={"phase": "email_monitor", "action": "outreach_reply_sent"},
                    )
                    self._notifier.notify(
                        "follow_up_needed",
                        parsed.get("subject", ""),
                        outreach_row_dict.get("company_name") or "",
                        "",
                    )
                    return
                except Exception as exc:
                    logger.warning(
                        "Outreach reply auto-send failed for outreach_id=%s (%s) — falling back to review queue",
                        outreach_id, exc,
                        extra={"phase": "email_monitor", "action": "outreach_reply_send_error"},
                    )

            review_id = self._db.create_review_item(
                "outreach_reply_draft",
                payload,
                entity_id=outreach_id,
                entity_table="outreach_log",
                reason=f"Reply to cold outreach from {parsed.get('sender', '')}",
            )
            self._db.update_outreach_status(outreach_id, "reply_drafted", review_queue_id=review_id)
            if payload.get("scheduling_context"):
                self._db.set_outreach_scheduling_offered(outreach_id)

            logger.info(
                "Outreach reply draft queued (review_id=%d, to=%s, needs_cv=%s)",
                review_id,
                payload.get("to"),
                payload.get("needs_cv"),
                extra={
                    "phase": "email_monitor",
                    "action": "outreach_reply_draft",
                    "review_id": review_id,
                },
            )
            self._notifier.notify(
                "follow_up_needed",
                parsed.get("subject", ""),
                outreach_row_dict.get("company_name") or "",
                "",
            )
        except Exception as exc:
            logger.warning(
                "Failed to queue outreach reply draft: %s",
                exc,
                extra={"phase": "email_monitor", "action": "outreach_reply_draft"},
            )

    def _handle_collaboration_reply(self, parsed: dict, outreach_row: object) -> None:
        """Handle a reply to a collaboration (builder-to-builder) outreach email.

        Drives a free-form conversation via CollaborationReplyDrafter. Reuses the
        existing calendar invite flow for scheduling. Never raises.
        """
        # Calendar invite takes priority — reuse existing flow unchanged
        ical_data = parsed.get("ical_data") or ""
        if ical_data and "METHOD:REQUEST" in ical_data.upper():
            self._handle_calendar_invite(parsed, outreach_row, ical_data)
            return

        outreach_row_dict = dict(outreach_row)  # type: ignore[arg-type]
        outreach_id = outreach_row_dict.get("id")
        company_name = outreach_row_dict.get("company_name") or ""

        outreach_meta = json.loads(outreach_row_dict.get("raw_json") or "{}")
        slots_already_offered = bool(outreach_meta.get("scheduling_slots_sent"))

        try:
            payload = self._collaboration_reply_drafter.process(
                parsed, outreach_row, slots_already_offered=slots_already_offered
            )
        except Exception as exc:
            logger.warning(
                "CollaborationReplyDrafter raised unexpectedly: %s",
                exc,
                extra={"phase": "email_monitor", "action": "collaboration_reply"},
            )
            return

        # Wire the Gmail thread_id to outreach_log so future replies resolve by thread
        thread_id_seen = parsed.get("thread_id") or ""
        if thread_id_seen and not outreach_row_dict.get("gmail_thread_id"):
            try:
                self._db.update_outreach_status(
                    outreach_id,
                    outreach_row_dict.get("status") or "sent",
                    gmail_thread_id=thread_id_seen,
                )
            except Exception:
                pass

        if payload is None:
            # Conversation closed or analysis failure
            try:
                self._db.update_outreach_status(outreach_id, "replied")
            except Exception:
                pass
            return

        action = payload.get("action")

        # Store this inbound turn in conversation history
        try:
            from email.utils import parseaddr as _parseaddr
            _, sender_email = _parseaddr(parsed.get("sender") or "")
            self._db.append_outreach_conversation_turn(
                outreach_id,
                role="them",
                body=parsed.get("body") or "",
                received_at=parsed.get("received_at") or "",
            )
        except Exception:
            pass

        if action == "hand_off":
            try:
                review_id = self._db.create_review_item(
                    "collab_review",
                    payload,
                    entity_id=outreach_id,
                    entity_table="outreach_log",
                    reason=f"Collaboration conversation requires human judgment: {payload.get('hand_off_reason', '')}",
                )
                self._db.update_outreach_status(
                    outreach_id, "reply_drafted", review_queue_id=review_id
                )
                self._notifier.notify(
                    "follow_up_needed",
                    parsed.get("subject", ""),
                    company_name,
                    "",
                )
                logger.info(
                    "Collaboration hand-off queued (review_id=%d, company=%r, reason=%r)",
                    review_id, company_name, payload.get("hand_off_reason"),
                    extra={"phase": "email_monitor", "action": "collaboration_hand_off"},
                )
            except Exception as exc:
                logger.warning(
                    "Failed to queue collaboration hand-off: %s",
                    exc,
                    extra={"phase": "email_monitor", "action": "collaboration_hand_off"},
                )
            return

        if action == "schedule":
            # Build scheduling context and fall through to a reply payload
            try:
                sched_ctx = payload.get("scheduling_context")
                if sched_ctx and sched_ctx.get("mode"):
                    # Already computed by drafter — use it directly as a continue payload
                    payload["action"] = "continue"
                    payload["body"] = ""  # draft prompt will handle body via review queue
                else:
                    # No calendar available — queue for human to handle scheduling
                    review_id = self._db.create_review_item(
                        "collab_review",
                        payload,
                        entity_id=outreach_id,
                        entity_table="outreach_log",
                        reason=f"Collaboration scheduling request from {company_name}",
                    )
                    self._db.update_outreach_status(
                        outreach_id, "reply_drafted", review_queue_id=review_id
                    )
                    self._db.set_outreach_scheduling_offered(outreach_id)
                    self._notifier.notify(
                        "follow_up_needed", parsed.get("subject", ""), company_name, ""
                    )
                    return
            except Exception as exc:
                logger.warning(
                    "Collaboration schedule handling failed: %s",
                    exc,
                    extra={"phase": "email_monitor", "action": "collaboration_schedule"},
                )
                return

        # action == "continue" (or schedule converted above)
        reply_body = payload.get("body") or ""
        if not reply_body:
            logger.warning(
                "Collaboration drafter returned empty body for %r — skipping",
                company_name,
                extra={"phase": "email_monitor", "action": "collaboration_reply"},
            )
            return

        auto_submit = bool(
            self._db.get_setting("limits.auto_submit_enabled", False)
        )

        try:
            if auto_submit:
                try:
                    self._client.send_reply(
                        to=payload["to"],
                        subject=payload["subject"],
                        body=reply_body,
                        thread_id=payload.get("thread_id") or "",
                        in_reply_to_message_id=payload.get("in_reply_to_message_id") or "",
                        resume_path=None,
                    )
                    self._db.update_outreach_status(outreach_id, "replied")
                    if payload.get("scheduling_context"):
                        self._db.set_outreach_scheduling_offered(outreach_id)
                    # Store our reply turn in conversation history
                    self._db.append_outreach_conversation_turn(
                        outreach_id, role="us", body=reply_body
                    )
                    self._notifier.notify(
                        "follow_up_needed", parsed.get("subject", ""), company_name, ""
                    )
                    logger.info(
                        "Collaboration reply auto-sent to %s (outreach_id=%s)",
                        payload.get("to"), outreach_id,
                        extra={"phase": "email_monitor", "action": "collaboration_reply_sent"},
                    )
                    return
                except Exception as exc:
                    logger.warning(
                        "Collaboration reply auto-send failed (outreach_id=%s): %s — falling back to review queue",
                        outreach_id, exc,
                        extra={"phase": "email_monitor", "action": "collaboration_reply_send_error"},
                    )

            review_id = self._db.create_review_item(
                "outreach_reply_draft",
                payload,
                entity_id=outreach_id,
                entity_table="outreach_log",
                reason=f"Collaboration reply to {parsed.get('sender', '')}",
            )
            self._db.update_outreach_status(
                outreach_id, "reply_drafted", review_queue_id=review_id
            )
            if payload.get("scheduling_context"):
                self._db.set_outreach_scheduling_offered(outreach_id)
            self._notifier.notify(
                "follow_up_needed", parsed.get("subject", ""), company_name, ""
            )
            logger.info(
                "Collaboration reply draft queued (review_id=%d, to=%s)",
                review_id, payload.get("to"),
                extra={"phase": "email_monitor", "action": "collaboration_reply_queued"},
            )
        except Exception as exc:
            logger.warning(
                "Failed to queue collaboration reply draft: %s",
                exc,
                extra={"phase": "email_monitor", "action": "collaboration_reply_draft"},
            )

    def _handle_calendar_invite(
        self, parsed: dict, outreach_row: object, ical_data: str
    ) -> None:
        """Handle a Google Calendar invite received in an outreach reply thread.

        If the proposed slot is free: auto-accepts via the Calendar API.
        If there's a conflict: queues a review item and fires a Discord notification.
        Never raises.
        """
        outreach_id = dict(outreach_row)["id"]  # type: ignore[arg-type]

        if self._scheduling_advisor is None or self._calendar_client is None:
            logger.info(
                "No calendar client — skipping invite auto-accept (outreach_id=%d)", outreach_id,
                extra={"phase": "email_monitor", "action": "calendar_invite"},
            )
            return

        uid = _parse_ical_field(ical_data, "UID")
        dtstart = _parse_ical_datetime(ical_data, "DTSTART")
        dtend = _parse_ical_datetime(ical_data, "DTEND")

        if not all([uid, dtstart, dtend]):
            logger.warning(
                "Could not parse ICS fields (outreach_id=%d) — skipping auto-accept",
                outreach_id,
                extra={"phase": "email_monitor", "action": "calendar_invite"},
            )
            return

        try:
            is_free, conflict_reason = self._scheduling_advisor.check_slot(dtstart, dtend)  # type: ignore[arg-type]
        except Exception as exc:
            logger.warning("check_slot raised: %s", exc)
            return

        if is_free:
            event = self._calendar_client.find_event_by_ical_uid(uid)  # type: ignore[arg-type]
            if event is None:
                logger.warning(
                    "Could not find calendar event for iCalUID=%s — invite not accepted", uid,
                    extra={"phase": "email_monitor", "action": "calendar_invite"},
                )
                return
            try:
                self._calendar_client.accept_event(event["id"], self._candidate_email)
                self._db.update_outreach_status(outreach_id, "replied")
                logger.info(
                    "Calendar invite auto-accepted (outreach_id=%d, uid=%s)",
                    outreach_id, uid,
                    extra={"phase": "email_monitor", "action": "calendar_invite_accepted"},
                )
            except Exception as exc:
                logger.warning(
                    "Failed to accept calendar invite (outreach_id=%d): %s", outreach_id, exc,
                    extra={"phase": "email_monitor", "action": "calendar_invite"},
                )
        else:
            try:
                import zoneinfo
                tz = zoneinfo.ZoneInfo("Africa/Johannesburg")
                local_start = dtstart.astimezone(tz)  # type: ignore[union-attr]
                local_end = dtend.astimezone(tz)  # type: ignore[union-attr]
                slot_str = (
                    f"{local_start.strftime('%a %-d %b %H:%M')}–"
                    f"{local_end.strftime('%H:%M SAST')}"
                )
                review_id = self._db.create_review_item(
                    "calendar_invite_conflict",
                    {
                        "ical_uid": uid,
                        "proposed_start": dtstart.isoformat(),  # type: ignore[union-attr]
                        "proposed_end": dtend.isoformat(),  # type: ignore[union-attr]
                        "slot_label": slot_str,
                        "conflict_reason": conflict_reason,
                        "sender": parsed.get("sender", ""),
                        "subject": parsed.get("subject", ""),
                    },
                    entity_id=outreach_id,
                    entity_table="outreach_log",
                    reason=f"Calendar invite conflict: {conflict_reason}",
                )
                logger.info(
                    "Calendar invite conflict queued for review (review_id=%d, reason=%s)",
                    review_id, conflict_reason,
                    extra={"phase": "email_monitor", "action": "calendar_invite_conflict"},
                )
                outreach_dict = dict(outreach_row)  # type: ignore[arg-type]
                self._notifier.notify(
                    "follow_up_needed",
                    parsed.get("subject", ""),
                    outreach_dict.get("company_name") or "",
                    "",
                )
            except Exception as exc:
                logger.warning(
                    "Failed to queue calendar invite conflict review: %s", exc,
                    extra={"phase": "email_monitor", "action": "calendar_invite"},
                )

    def _queue_outreach_redirect_job(self, payload: dict, outreach_row: object) -> None:
        """Create a discovery job record for a URL embedded in an outreach reply.

        When a contact replies "here's the job posting: <url>", we create a
        minimal job record so it enters the scoring + application pipeline.
        Never raises — errors are logged.
        """
        from envoy.discovery.schemas import Job

        job_url = payload["job_url"]
        outreach_dict = dict(outreach_row)  # type: ignore[arg-type]
        company_name = outreach_dict.get("company_name") or "Unknown"
        source = f"outreach_{outreach_dict.get('source', 'hn')}"

        try:
            import hashlib
            external_id = f"{source}_{hashlib.sha256(job_url.encode()).hexdigest()[:12]}"
            job = Job(
                source=source,
                external_id=external_id,
                title=f"Role at {company_name}",
                company_name=company_name,
                description=f"Referred via outreach reply. Apply: {job_url}",
                apply_url=job_url,
                url=job_url,
            )
            self._discovery_handler.process([job], source=source)  # type: ignore[union-attr]
            logger.info(
                "Outreach redirect job queued for discovery: %s (%s)",
                company_name,
                job_url,
                extra={"phase": "email_monitor", "action": "outreach_redirect_discovery"},
            )
        except Exception as exc:
            logger.warning(
                "Failed to queue outreach redirect job for %s: %s",
                job_url,
                exc,
                extra={"phase": "email_monitor", "action": "outreach_redirect_discovery"},
            )

    # ------------------------------------------------------------------
    # Phase 11a: inbound outreach handling
    # ------------------------------------------------------------------

    def _check_inbound_outreach(
        self,
        parsed: dict,
        raw_message: dict,
        email_log_id: int,
    ) -> str:
        """Determine whether an unlinked unknown email is recruiter outreach.

        Returns ``"inbound_outreach"`` if confirmed and handled, otherwise
        ``"unknown"``.

        Flow:
        1. LLM Call 1 — classify_inbound() → category + tier (classifier.py)
        2. PDF attachment extraction (safe, text-only, 500 KB cap)
        3. LLM Call 2 — extract_job() → structured job fields
        4. LLM Call 3 — generate_reply() → draft subject + body
        5. upsert_job(source="inbound_email", via_inbound_email=True, ...)
        6. create_review_item(type="inbound_reply") — pending or auto-sent
        7. Discord notification at tier priority
        """
        # --- Step 1: classify ---
        category, confidence, tier = self._classifier.classify_inbound(parsed)
        if category != "inbound_outreach" or confidence < 0.7:
            return "unknown"

        logger.info(
            "Inbound outreach detected from %s (tier=%s, confidence=%.2f)",
            parsed.get("sender", ""),
            tier,
            confidence,
            extra={"phase": "email_monitor", "action": "inbound_outreach", "tier": tier},
        )

        # --- Step 2: attachment extraction + intent classification ---
        doc_text, doc_mime = extract_document_text(raw_message, gmail_client=self._client)
        attachment_text: str | None = None
        if doc_text:
            if self._inbound_parser.classify_document_intent(doc_text):
                attachment_text = doc_text
                logger.info(
                    "Attachment classified as job document (mime=%s, %d chars) — including in extraction",
                    doc_mime, len(doc_text),
                    extra={"phase": "email_monitor", "action": "inbound_outreach"},
                )
            else:
                logger.info(
                    "Attachment is not a job document (mime=%s) — dropped from extraction",
                    doc_mime,
                    extra={"phase": "email_monitor", "action": "inbound_outreach"},
                )

        # --- Step 3: job extraction ---
        extracted = self._inbound_parser.extract_job(parsed, attachment_text)

        # --- Step 4: draft reply ---
        draft = self._inbound_parser.generate_reply(parsed, extracted, tier)

        # --- Step 5: create job record (deduplicated) ---
        _, sender_email = parseaddr(parsed.get("sender") or "")
        sender_email = sender_email.lower() or (parsed.get("sender") or "")[:200]

        role_title = extracted.get("role_title") or "Inbound Opportunity"
        company = extracted.get("company")

        # Dedup: inbound emails about the same role must not create extra job rows.
        # Check by hash first (catches prior inbound jobs), then by company+title
        # (catches manually-entered jobs and cross-source rows with no hash set).
        dedup_hash = compute_dedup_hash(company or "", role_title, "")
        existing_job = self._db.get_job_by_dedup_hash(dedup_hash)
        if existing_job is None and company:
            existing_job = self._db.get_job_by_company_title(company, role_title)

        if existing_job is not None:
            job_id = existing_job["id"]
            logger.info(
                "Inbound email matched existing job %d (%s @ %s) — reusing, no new row",
                job_id,
                role_title,
                company,
                extra={"phase": "email_monitor", "action": "inbound_outreach"},
            )
        else:
            try:
                job_id = self._db.upsert_job(
                    source="inbound_email",
                    external_id=f"inbound_{parsed['message_id']}",
                    title=role_title,
                    company=company,
                    location=extracted.get("location"),
                    remote=bool(extracted.get("remote")),
                    ats_type="inbound_email",
                    salary_min=extracted.get("salary_min"),
                    salary_max=extracted.get("salary_max"),
                    salary_currency=extracted.get("currency"),
                    description=parsed.get("body", "")[:5000],
                    raw_json={
                        "inbound": True,
                        "sender": parsed.get("sender"),
                        "message_id": parsed["message_id"],
                        "tier": tier,
                        "tech_stack": extracted.get("tech_stack", []),
                        "notes": extracted.get("notes", ""),
                    },
                    via_inbound_email=True,
                    inbound_sender=sender_email,
                )
            except Exception as exc:
                logger.warning(
                    "Failed to upsert inbound job: %s",
                    exc,
                    extra={"phase": "email_monitor", "action": "inbound_outreach"},
                )
                return "unknown"
            # Store the hash so subsequent emails about this role are caught by
            # the fast hash path rather than falling through to the title scan.
            self._db.update_job_dedup_hash(job_id, dedup_hash, None)

        # --- Step 6: review queue item ---
        original_subject = (parsed.get("subject") or "").strip()
        reply_subject = (
            draft["subject"]
            if draft["subject"].lower().startswith("re:")
            else f"Re: {original_subject}"
        )

        payload = {
            "to": sender_email,
            "subject": reply_subject,
            "body": draft["body"],
            "in_reply_to_message_id": parsed["message_id"],
            "thread_id": parsed.get("thread_id") or "",
            "job_id": job_id,
            "tier": tier,
            "extracted": extracted,
            "email_log_id": email_log_id,
            "auto_sent": False,
        }

        settings = self._db.get_settings()
        auto_submit = bool(settings.get("limits.auto_submit_enabled", False))

        if auto_submit and tier != "speculative":
            # Auto-send the draft and record it as already resolved
            try:
                self._client.send_reply(
                    to=sender_email,
                    subject=reply_subject,
                    body=draft["body"],
                    thread_id=parsed.get("thread_id") or "",
                    in_reply_to_message_id=parsed["message_id"],
                )
                payload["auto_sent"] = True
                review_id = self._db.create_review_item(
                    "inbound_reply",
                    payload,
                    entity_id=job_id,
                    entity_table="jobs",
                    reason=f"Auto-sent inbound reply (tier={tier})",
                    confidence=confidence,
                )
                self._db.resolve_review_item(review_id, "approved", notes="auto-sent")
                logger.info(
                    "Inbound reply auto-sent to %s (job_id=%d, tier=%s)",
                    sender_email, job_id, tier,
                    extra={
                        "phase": "email_monitor",
                        "action": "inbound_auto_sent",
                        "job_id": job_id,
                        "tier": tier,
                    },
                )
            except Exception as exc:
                logger.warning(
                    "Auto-send failed for inbound reply to %s: %s — queuing for manual review",
                    sender_email,
                    exc,
                    extra={"phase": "email_monitor", "action": "inbound_auto_sent"},
                )
                payload["auto_sent"] = False
                self._db.create_review_item(
                    "inbound_reply",
                    payload,
                    entity_id=job_id,
                    entity_table="jobs",
                    reason=f"Inbound recruiter outreach (tier={tier}) — auto-send failed",
                    confidence=confidence,
                )
        else:
            # Queue for manual review — "APPROVE & SEND" in dashboard
            self._db.create_review_item(
                "inbound_reply",
                payload,
                entity_id=job_id,
                entity_table="jobs",
                reason=f"Inbound recruiter outreach (tier={tier})",
                confidence=confidence,
            )

        # --- Step 7: Discord notification ---
        notify_category = f"inbound_{tier}" if tier else "inbound_outreach"
        self._notifier.notify(
            notify_category,
            parsed.get("subject", ""),
            role_title,
            company or "",
        )

        return "inbound_outreach"

    # Category → application state mapping
    _CATEGORY_TO_STATE: dict[str, str] = {
        "rejection":        "rejected",
        "interview_invite": "interview_scheduled",
        "assessment":       "assessment_sent",
        "offer":            "offer_received",
    }

    def _advance_application_state(self, app_id: int, category: str) -> None:
        """Attempt to advance application state based on email category. Logs and continues on failure."""
        new_state = self._CATEGORY_TO_STATE.get(category)
        if new_state is None:
            return  # automated_ack, follow_up_needed, unknown — no state change
        try:
            self._db.update_application_state(app_id, new_state)
            logger.info(
                "Application %d advanced to %s",
                app_id,
                new_state,
                extra={"phase": "email_monitor", "action": "state_advance", "app_id": app_id, "state": new_state},
            )
        except ValueError as exc:
            logger.warning(
                "Could not advance application %d to %s: %s",
                app_id,
                new_state,
                exc,
                extra={"phase": "email_monitor", "action": "state_advance", "app_id": app_id},
            )

    def _get_job_info(self, app_id: int) -> tuple[str, str]:
        """Return (job_title, company_name) for the given application id."""
        row = self._db._conn.execute(
            """
            SELECT j.title, COALESCE(c.name, j.company) AS company
            FROM applications a
            JOIN jobs j ON a.job_id = j.id
            LEFT JOIN companies c ON j.company_id = c.id
            WHERE a.id = ?
            """,
            (app_id,),
        ).fetchone()
        if row:
            return row["title"] or "", row["company"] or ""
        return "", ""

    def _link_application(self, email: dict) -> int | None:
        """Try to link the email to an application record via email alias or thread_id."""
        to_header = email.get("to", "")

        # Step 1a: hashed alias format — +{8hexchars}@
        # Reverse by hashing all known app_ids (O(n), n is hundreds at most).
        new_match = re.search(r"\+([0-9a-f]{8})@", to_header, re.IGNORECASE)
        if new_match:
            tag = new_match.group(1).lower()
            for row in self._db.get_all_applications():
                if _app_alias_tag(row["id"]) == tag:
                    return row["id"]
            logger.warning(
                "hashed alias tag found but no matching application",
                extra={
                    "phase": "email_monitor",
                    "action": "link_application",
                    "tag": tag,
                    "to": to_header,
                },
            )
            return None

        # Step 1b: legacy format — +app{integer}@ (backward compat for existing rows)
        old_match = re.search(r"\+app(\d+)@", to_header, re.IGNORECASE)
        if old_match:
            app_id = int(old_match.group(1))
            row = self._db.get_application(app_id)
            if row is None:
                logger.warning(
                    "+app tag found but no matching application row",
                    extra={
                        "phase": "email_monitor",
                        "action": "link_application",
                        "app_id": app_id,
                        "to": to_header,
                    },
                )
                return None
            return app_id

        # Step 2: thread_id lookup
        if email.get("thread_id"):
            row = self._db.get_application_by_thread_id(email["thread_id"])
            if row:
                return row["id"]

        # Step 3: platform sender-domain matching
        # Freelance platforms (PPH, Freelancer, Upwork, etc.) send outcome emails
        # to the candidate's real address — no +alias in the To field. Match by
        # job source derived from the sender domain, then narrow by title if there
        # are multiple open applications on the same platform.
        app_id = self._link_by_platform_sender(email)
        if app_id is not None:
            return app_id

        return None

    # Sender domain fragment → job source name (matches jobs.source values)
    _PLATFORM_SENDER_DOMAINS: dict[str, str] = {
        "peopleperhour.com":    "peopleperhour",
        "freelancer.com":       "freelancer",
        "truelancer.com":       "truelancer",
        "twine.net":            "twine",
        "twinehq.com":          "twine",
        "upwork.com":           "upwork",
        # SmartRecruiters sends from notification@smartrecruiters.com when the
        # company hasn't configured a custom sender — and some companies (e.g. Wise)
        # also send from their own domain (wise.jobs).  Both are caught here via the
        # source=smartrecruiters lookup so the title-disambiguation step can match.
        "smartrecruiters.com":  "smartrecruiters",
    }

    def _link_by_platform_sender(self, email: dict) -> int | None:
        """Link a platform outcome email to an application by sender domain + optional title match."""
        sender = (email.get("sender") or "").lower()
        subject = (email.get("subject") or "").lower()
        # Search both subject and body — platforms like PPH put the job title in the
        # body ("Steven didn't accept your Proposal Full Stack Developer...") not subject.
        # Use 3000 chars since HTML emails often have large <style> blocks before body text.
        body = (email.get("body") or "").lower()
        searchable = subject + " " + body[:3000]

        platform = None
        for domain, source in self._PLATFORM_SENDER_DOMAINS.items():
            if domain in sender:
                platform = source
                break

        if platform is None:
            return None

        rows = self._db._conn.execute(
            """
            SELECT a.id, j.title, j.url, j.apply_url
            FROM applications a
            JOIN jobs j ON a.job_id = j.id
            WHERE j.source = ?
              AND a.state IN ('submitted', 'awaiting_approval', 'ready_to_submit')
            ORDER BY a.last_updated DESC
            """,
            (platform,),
        ).fetchall()

        if not rows:
            logger.debug(
                "Platform sender match (%s) but no open applications for source=%r",
                sender,
                platform,
                extra={"phase": "email_monitor", "action": "link_platform_sender"},
            )
            return None

        if len(rows) == 1:
            logger.info(
                "Linked email to application %d via platform sender domain (%s)",
                rows[0]["id"],
                platform,
                extra={"phase": "email_monitor", "action": "link_platform_sender", "app_id": rows[0]["id"]},
            )
            return rows[0]["id"]

        # Multiple open applications — try to narrow by title substring in subject+body
        searchable_norm = re.sub(r" +", " ", re.sub(r"[^a-z0-9 ]", "", searchable))
        for row in rows:
            title = (row["title"] or "").lower()
            if not title:
                continue
            # Collapse whitespace so double-space titles ("Developer  Education") still match
            title_norm = re.sub(r" +", " ", re.sub(r"[^a-z0-9 ]", "", title)).strip()
            # Match if the first 30 chars of the normalised title appear in the searchable text
            title_prefix = title_norm[:30].strip()
            if title_prefix and title_prefix in searchable_norm:
                logger.info(
                    "Linked email to application %d via platform+title match (%s / %r)",
                    row["id"],
                    platform,
                    row["title"],
                    extra={"phase": "email_monitor", "action": "link_platform_sender", "app_id": row["id"]},
                )
                return row["id"]

        # Title match failed — fall back to URL overlap.
        # PPH and Freelancer both include a "View Project" link in notification emails
        # whose path matches the URL stored on the job.  Strip query-strings and trailing
        # slashes so redirect-wrapped and clean links both hit.
        email_url_bases: set[str] = {
            re.split(r"[?#]", u)[0].rstrip("/")
            for u in re.findall(r"https?://[^\s\"'<>\]]+", searchable)
        }
        if email_url_bases:
            for row in rows:
                for col in (row["url"], row["apply_url"]):
                    if not col:
                        continue
                    base = re.split(r"[?#]", col)[0].rstrip("/")
                    if not base:
                        continue
                    # Exact match, or the email URL extends the job URL (e.g. tracking params
                    # were stripped from the stored URL but the path root is the same).
                    if base in email_url_bases or any(
                        eu == base or eu.startswith(base + "/") for eu in email_url_bases
                    ):
                        logger.info(
                            "Linked email to application %d via platform+URL match (%s / %r)",
                            row["id"],
                            platform,
                            col,
                            extra={"phase": "email_monitor", "action": "link_platform_sender", "app_id": row["id"]},
                        )
                        return row["id"]

        logger.warning(
            "Platform sender match (%s) but could not disambiguate among %d open applications",
            platform,
            len(rows),
            extra={"phase": "email_monitor", "action": "link_platform_sender"},
        )
        return None
