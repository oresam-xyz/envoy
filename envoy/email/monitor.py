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
from email.utils import parsedate_to_datetime
from datetime import timezone
from typing import TYPE_CHECKING

from envoy.email.classifier import EmailClassifier
from envoy.email.gmail_client import GmailClient, GmailClientError
from envoy.email.notifier import DiscordNotifier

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
    return {
        "message_id": raw["id"],
        "thread_id": raw.get("threadId", ""),
        "sender": headers.get("from", ""),
        "to": headers.get("to", ""),
        "subject": headers.get("subject", ""),
        "received_at": received_at,
        "body": _extract_body(payload),
        "html_body": _extract_html_body(payload),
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
        app_id = self._link_application(parsed)

        self._db.log_email(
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
                # parse_all() returned [] — log and fall through to classifier
                logger.warning(
                    "Alert adapter %r matched but parse_all() returned no jobs — falling through to classifier",
                    adapter.name,
                    extra={
                        "phase": "email_monitor",
                        "action": "job_alert_parse_fail",
                        "message_id": message_id,
                    },
                )
                break  # one adapter owns this email; don't try others after a detect() hit

        # --- Phase 5b: classify and write back category ---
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
