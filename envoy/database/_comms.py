from __future__ import annotations
import json
import sqlite3
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from envoy.database._utils import _now


class _CommsMixin:
    if TYPE_CHECKING:
        _conn: sqlite3.Connection

    # ------------------------------------------------------------------
    # Phase 5a: Email log
    # ------------------------------------------------------------------

    def log_email(
        self,
        message_id: str,
        app_id: int | None,
        received_at: str,
        sender: str,
        subject: str,
        body_snippet: str,
        raw_json: str,
    ) -> int:
        """Insert a new email_log row. Returns the inserted row id.

        Skips silently if message_id already exists (idempotent).
        """
        cur = self._conn.execute(
            """
            INSERT OR IGNORE INTO email_log
                (message_id, application_id, received_at, sender, subject, body_snippet, raw_json)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (message_id, app_id, received_at, sender, subject, body_snippet, raw_json),
        )
        self._conn.commit()
        return cur.lastrowid or 0

    def get_email_log_by_message_id(self, message_id: str) -> sqlite3.Row | None:
        """Return the email_log row for message_id, or None (used for dedup)."""
        return self._conn.execute(
            "SELECT * FROM email_log WHERE message_id = ?", (message_id,)
        ).fetchone()

    def update_email_log_category(self, message_id: str, category: str) -> None:
        """Write the classified category back to the email_log row."""
        self._conn.execute(
            "UPDATE email_log SET category = ? WHERE message_id = ?",
            (category, message_id),
        )
        self._conn.commit()

    def get_email_log(
        self,
        *,
        application_id: int | None = None,
        category: str | None = None,
        categories: list[str] | None = None,
        actioned: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[sqlite3.Row]:
        """Paginated email_log joined to job title + company. ORDER BY received_at DESC."""
        conditions: list[str] = []
        params: list = []

        if application_id is not None:
            conditions.append("el.application_id = ?")
            params.append(application_id)
        if categories is not None:
            ph = ",".join("?" * len(categories))
            conditions.append(f"el.category IN ({ph})")
            params.extend(categories)
        elif category is not None:
            conditions.append("el.category = ?")
            params.append(category)
        if actioned is not None:
            conditions.append("el.actioned = ?")
            params.append(1 if actioned else 0)

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

        return self._conn.execute(
            f"""
            SELECT el.*,
                   j.title AS job_title,
                   COALESCE(c.name, j.company) AS company_name
            FROM email_log el
            LEFT JOIN applications a ON el.application_id = a.id
            LEFT JOIN jobs j ON a.job_id = j.id
            LEFT JOIN companies c ON j.company_id = c.id
            {where}
            ORDER BY el.received_at DESC
            LIMIT ? OFFSET ?
            """,
            params + [limit, offset],
        ).fetchall()

    def count_email_log(
        self,
        *,
        application_id: int | None = None,
        category: str | None = None,
        categories: list[str] | None = None,
        actioned: bool | None = None,
    ) -> int:
        """Return total count matching the given filters."""
        conditions: list[str] = []
        params: list = []

        if application_id is not None:
            conditions.append("application_id = ?")
            params.append(application_id)
        if categories is not None:
            ph = ",".join("?" * len(categories))
            conditions.append(f"category IN ({ph})")
            params.extend(categories)
        elif category is not None:
            conditions.append("category = ?")
            params.append(category)
        if actioned is not None:
            conditions.append("actioned = ?")
            params.append(1 if actioned else 0)

        where = ("WHERE " + " AND ".join(conditions)) if conditions else ""
        return self._conn.execute(
            f"SELECT COUNT(*) FROM email_log {where}", params
        ).fetchone()[0]

    def action_email(self, email_log_id: int) -> None:
        """Set actioned=1 on an email_log row."""
        self._conn.execute(
            "UPDATE email_log SET actioned = 1 WHERE id = ?", (email_log_id,)
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Review queue
    # ------------------------------------------------------------------

    def create_review_item(
        self,
        type: str,
        payload_original: dict,
        *,
        entity_id: int | None = None,
        entity_table: str | None = None,
        reason: str | None = None,
        confidence: float | None = None,
    ) -> int:
        """Insert a new pending review item; return its id."""
        cur = self._conn.execute(
            """INSERT INTO review_queue
               (type, entity_id, entity_table, payload_original, reason, confidence, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (
                type,
                entity_id,
                entity_table,
                json.dumps(payload_original),
                reason,
                confidence,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def get_review_item(self, review_id: int) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM review_queue WHERE id = ?", (review_id,)
        ).fetchone()

    def get_pending_review_items(self, type: str | None = None) -> list[sqlite3.Row]:
        # Exclude items where the outgoing 'to' address is the candidate's own inbox.
        _self_filter = (
            " AND LOWER(json_extract(payload_original, '$.to')) IS NOT"
            " LOWER((SELECT json_extract(data_json, '$.email') FROM candidate_profile WHERE id = 1))"
        )
        if type:
            return self._conn.execute(
                "SELECT * FROM review_queue WHERE status = 'pending' AND type = ?"
                + _self_filter
                + " ORDER BY created_at ASC",
                (type,),
            ).fetchall()
        return self._conn.execute(
            "SELECT * FROM review_queue WHERE status = 'pending'"
            " AND type != 'outreach_contact'"
            + _self_filter
            + " ORDER BY created_at ASC"
        ).fetchall()

    def count_pending_review_items(self) -> int:
        row = self._conn.execute(
            "SELECT COUNT(*) FROM review_queue WHERE status = 'pending'"
        ).fetchone()
        return row[0] if row else 0

    def update_review_payload_edited(self, review_id: int, payload_edited: dict) -> None:
        self._conn.execute(
            "UPDATE review_queue SET payload_edited = ? WHERE id = ?",
            (json.dumps(payload_edited), review_id),
        )
        self._conn.commit()

    def resolve_review_item(
        self,
        review_id: int,
        status: str,
        notes: str | None = None,
    ) -> None:
        self._conn.execute(
            "UPDATE review_queue SET status = ?, resolved_at = ?, resolution_notes = ? WHERE id = ?",
            (status, datetime.now(timezone.utc).isoformat(), notes, review_id),
        )
        self._conn.commit()

    def get_pending_system_alert(self, alert_key: str) -> sqlite3.Row | None:
        """Return an existing pending system_alert with this alert_key, or None."""
        return self._conn.execute(
            """SELECT id FROM review_queue
                WHERE type = 'system_alert' AND status = 'pending'
                  AND json_extract(payload_original, '$.alert_key') = ?
                LIMIT 1""",
            (alert_key,),
        ).fetchone()

    # ------------------------------------------------------------------
    # Outreach log
    # ------------------------------------------------------------------

    def create_outreach(
        self,
        source: str,
        company_name: str | None,
        contact_email: str | None,
        contact_name: str | None,
        contact_source: str | None,
        contact_confidence: float | None,
        subject: str | None,
        body: str | None,
        raw_json: str,
    ) -> int:
        cur = self._conn.execute(
            """INSERT INTO outreach_log
               (source, company_name, contact_email, contact_name, contact_source,
                contact_confidence, subject, body, raw_json, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                source, company_name, contact_email, contact_name, contact_source,
                contact_confidence, subject, body, raw_json,
                datetime.now(timezone.utc).isoformat(),
            ),
        )
        self._conn.commit()
        return cur.lastrowid  # type: ignore[return-value]

    def update_outreach_status(
        self,
        outreach_id: int,
        status: str,
        *,
        review_queue_id: int | None = None,
        sent_at: str | None = None,
        gmail_thread_id: str | None = None,
    ) -> None:
        self._conn.execute(
            """UPDATE outreach_log
               SET status = ?,
                   review_queue_id = COALESCE(?, review_queue_id),
                   sent_at = COALESCE(?, sent_at),
                   gmail_thread_id = COALESCE(?, gmail_thread_id)
               WHERE id = ?""",
            (status, review_queue_id, sent_at, gmail_thread_id or None, outreach_id),
        )
        self._conn.commit()

    def has_sent_outreach_to(self, contact_email: str) -> bool:
        """Return True if an outreach email has already been sent to this address."""
        row = self._conn.execute(
            "SELECT 1 FROM outreach_log"
            " WHERE LOWER(contact_email) = LOWER(?)"
            " AND status IN ('sent', 'reply_drafted', 'replied', 'bounced')"
            " LIMIT 1",
            (contact_email,),
        ).fetchone()
        return row is not None

    def get_outreach_by_thread_id(self, gmail_thread_id: str) -> sqlite3.Row | None:
        """Return the most recent sent outreach in this Gmail thread, or None."""
        return self._conn.execute(
            "SELECT * FROM outreach_log WHERE gmail_thread_id = ?"
            " AND status IN ('sent', 'reply_drafted') ORDER BY created_at DESC LIMIT 1",
            (gmail_thread_id,),
        ).fetchone()

    def get_outreach_by_sender(self, sender_email: str) -> sqlite3.Row | None:
        """Return the most recent sent outreach matching this reply sender, or None.

        Tries exact email match first, then falls back to domain match — handles
        cases where we emailed a group address (e.g. hiring@co.com) and a named
        employee (e.g. andrew@co.com) replies.
        """
        row = self._conn.execute(
            "SELECT * FROM outreach_log WHERE LOWER(contact_email) = LOWER(?)"
            " AND status IN ('sent', 'reply_drafted') ORDER BY created_at DESC LIMIT 1",
            (sender_email,),
        ).fetchone()
        if row is not None:
            return row

        # Domain fallback — skip generic consumer mail providers to avoid false positives
        _GENERIC_DOMAINS = frozenset({
            "gmail.com", "googlemail.com", "yahoo.com", "yahoo.co.uk",
            "hotmail.com", "outlook.com", "live.com", "protonmail.com",
            "icloud.com", "me.com", "aol.com",
        })
        if "@" in sender_email:
            domain = sender_email.split("@", 1)[1].lower()
            if domain in _GENERIC_DOMAINS:
                return None
            row = self._conn.execute(
                "SELECT * FROM outreach_log"
                " WHERE LOWER(contact_email) LIKE ?"
                " AND status IN ('sent', 'reply_drafted') ORDER BY created_at DESC LIMIT 1",
                (f"%@{domain}",),
            ).fetchone()
        return row

    def get_outreach_conversation(self, outreach_id: int) -> list[dict]:
        """Return accumulated conversation turns for a collaboration outreach.

        Stored as a JSON array in outreach_log.raw_json["conversation"]. Returns
        an empty list if no conversation history exists yet.
        """
        row = self._conn.execute(
            "SELECT raw_json FROM outreach_log WHERE id = ?", (outreach_id,)
        ).fetchone()
        if not row or not row["raw_json"]:
            return []
        try:
            meta = json.loads(row["raw_json"])
            return list(meta.get("conversation") or [])
        except (json.JSONDecodeError, TypeError):
            return []

    def append_outreach_conversation_turn(
        self,
        outreach_id: int,
        role: str,
        body: str,
        received_at: str | None = None,
    ) -> None:
        """Append a conversation turn to outreach_log.raw_json["conversation"].

        role: "us" or "them". Idempotent on duplicate body content.
        """
        row = self._conn.execute(
            "SELECT raw_json FROM outreach_log WHERE id = ?", (outreach_id,)
        ).fetchone()
        if not row:
            return
        try:
            meta: dict = json.loads(row["raw_json"] or "{}")
        except (json.JSONDecodeError, TypeError):
            meta = {}
        turns: list[dict] = list(meta.get("conversation") or [])
        turns.append({"role": role, "body": body[:1000], "at": received_at or ""})
        meta["conversation"] = turns
        self._conn.execute(
            "UPDATE outreach_log SET raw_json = ? WHERE id = ?",
            (json.dumps(meta), outreach_id),
        )
        self._conn.commit()

    def set_outreach_scheduling_offered(self, outreach_id: int) -> None:
        """Mark that scheduling slots have been offered for this outreach row."""
        row = self._conn.execute(
            "SELECT raw_json FROM outreach_log WHERE id = ?", (outreach_id,)
        ).fetchone()
        if not row:
            return
        meta = json.loads(row["raw_json"] or "{}")
        meta["scheduling_slots_sent"] = True
        self._conn.execute(
            "UPDATE outreach_log SET raw_json = ? WHERE id = ?",
            (json.dumps(meta), outreach_id),
        )
        self._conn.commit()

    def get_outreach_log(
        self,
        *,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[sqlite3.Row]:
        if status:
            return self._conn.execute(
                "SELECT * FROM outreach_log WHERE status = ?"
                " ORDER BY created_at DESC LIMIT ? OFFSET ?",
                (status, limit, offset),
            ).fetchall()
        return self._conn.execute(
            "SELECT * FROM outreach_log ORDER BY created_at DESC LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()
