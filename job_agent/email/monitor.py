"""
Email monitor — Phase 5a: Gmail infrastructure.

Polls the candidate's Gmail inbox for employer responses, links them to
application records via the +app{id} addressing scheme, and persists them
to email_log.

Phase 5b stubs (classification) and Phase 5c stubs (notifications) are
present but raise NotImplementedError — do not implement them here.
"""

from __future__ import annotations

import base64
import json
import logging
import re
from email.utils import parsedate_to_datetime
from datetime import timezone
from typing import TYPE_CHECKING

from job_agent.email.gmail_client import GmailClient, GmailClientError

if TYPE_CHECKING:
    from job_agent.credentials.store import CredentialsStore
    from job_agent.database.tracker import DatabaseTracker

logger = logging.getLogger("job_agent.email.monitor")


class EmailMonitorError(Exception):
    pass


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------


def _is_gmail_address(address: str) -> bool:
    return address.lower().endswith(("@gmail.com", "@googlemail.com"))


def _extract_body(payload: dict) -> str:
    """Walk the MIME tree and return the first usable text body."""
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

    return {
        "message_id": raw["id"],
        "thread_id": raw.get("threadId", ""),
        "sender": headers.get("from", ""),
        "to": headers.get("to", ""),
        "subject": headers.get("subject", ""),
        "received_at": received_at,
        "body": _extract_body(raw.get("payload", {})),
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

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def poll(self) -> list[dict]:
        """Fetch and process all unread inbox messages. Returns processed email dicts."""
        message_ids = self._client.list_unread_message_ids()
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
        return results

    def classify(self, email: dict) -> str:
        # TODO Phase 5b: keyword heuristics + LLM fallback
        raise NotImplementedError("EmailMonitor.classify() — Phase 5b")

    def notify(self, email: dict, category: str) -> None:
        # TODO Phase 5c: Discord webhook, browser push, dashboard alert queue
        raise NotImplementedError("EmailMonitor.notify() — Phase 5c")

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _process_message(self, message_id: str) -> dict | None:
        """Process a single message. Returns the email dict or None if already logged."""
        existing = self._db.get_email_log_by_message_id(message_id)
        if existing:
            # Already processed — mark read in case it was missed last time
            self._client.mark_read(message_id)
            return None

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

        if app_id is not None:
            self._db.update_application_email_status(
                app_id=app_id,
                gmail_thread_id=parsed["thread_id"] or None,
                email_status="received",
                last_email_at=parsed["received_at"],
            )

        # Mark read only after successful DB write
        self._client.mark_read(message_id)

        return {**parsed, "application_id": app_id}

    def _link_application(self, email: dict) -> int | None:
        """Try to link the email to an application record via +app{id} addressing."""
        to_header = email.get("to", "")
        match = re.search(r"\+app(\d+)@", to_header, re.IGNORECASE)
        if match:
            app_id = int(match.group(1))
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

        # TODO Phase 5b: thread_id lookup → fuzzy LLM match → flag unlinked
        return None
