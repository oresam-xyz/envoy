from __future__ import annotations
import json
import sqlite3
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from envoy.database._utils import _now


ApplicationStatus = str  # "discovered" | "applied" | "rejected" | "responded" | "interviewing" | "offer"
VALID_STATUSES = {"discovered", "applied", "rejected", "responded", "interviewing", "offer"}

# Phase 4 application flow states (separate from VALID_STATUSES above).
# Transitions are forward-only: pending → form_fetched → (needs_input | ready_to_submit) → submitted
# Phase 5b adds post-submission states driven by email classification.
ApplicationState = str
VALID_APPLICATION_STATES = {
    "pending", "form_fetched", "needs_input", "ready_to_submit", "submitted",
    # Phase 4g — manual approve mode
    "awaiting_approval",
    # Post-submission (Phase 5b — email-driven)
    "rejected", "interview_scheduled", "assessment_sent", "offer_received",
    # No adapter matched apply_url — surfaced in dashboard for manual follow-up
    "unknown_ats",
    # Bot-protection wall hit; review queue item created for manual retry/dismiss
    "ats_blocked",
    # Phase 4h.5 — max auto-submit retries exceeded; exits only via RETRY in review queue
    "submit_failed",
}
_STATE_TRANSITIONS: dict[str, set[str]] = {
    "pending":              {"form_fetched", "unknown_ats", "rejected", "submitted"},
    "form_fetched":         {"needs_input", "ready_to_submit", "rejected"},
    "needs_input":          {"ready_to_submit", "form_fetched", "rejected"},
    "ready_to_submit":      {"submitted", "awaiting_approval"},
    "awaiting_approval":    {"submitted", "rejected", "unknown_ats", "submit_failed"},
    # Phase 4h.5 — exits only via reset_submit_failed() raw SQL (same pattern as ats_blocked)
    "submit_failed":        {"awaiting_approval"},
    "submitted":            {"rejected", "interview_scheduled", "assessment_sent", "offer_received"},
    "assessment_sent":      {"rejected", "interview_scheduled"},
    "interview_scheduled":  {"rejected", "offer_received"},
    "unknown_ats":          {"rejected"},
    # Entry (any → ats_blocked) and retry reset use raw SQL in set/reset_application_blocked.
    # Only exit declared here is the dismiss path via update_application_state().
    "ats_blocked":          {"rejected"},
}


class _ApplicationsMixin:
    if TYPE_CHECKING:
        _conn: sqlite3.Connection

    # States that are considered "active" — a second application must not be
    # created for the same job while one of these is outstanding.
    # Includes 'submitted' so a re-run after a successful submission doesn't
    # create a phantom duplicate (mirrors the 4406 case).
    _ACTIVE_STATES = frozenset({
        "pending", "form_fetched", "needs_input", "ready_to_submit",
        "awaiting_approval", "submitted", "ats_blocked", "submit_failed",
    })

    def create_application(
        self,
        job_id: int,
        *,
        status: ApplicationStatus = "discovered",
        resume_version: str | None = None,
        cover_letter: str | None = None,
        adapter_used: str | None = None,
        notes: str | None = None,
    ) -> int:
        """Create a new application record. Returns the application id.

        Idempotent: if an active application (pending / form_fetched /
        needs_input / ready_to_submit / awaiting_approval / ats_blocked) already
        exists for this job_id, its id is returned without creating a duplicate row.
        This guards against concurrent orchestrator cycles both calling
        create_application for the same job before either has committed.
        """
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status: {status!r}. Must be one of {VALID_STATUSES}")

        # Safety net: return the existing active app rather than creating a duplicate.
        placeholders = ",".join("?" * len(self._ACTIVE_STATES))
        existing = self._conn.execute(
            f"SELECT id FROM applications WHERE job_id = ? AND state IN ({placeholders})"
            " ORDER BY id DESC LIMIT 1",
            (job_id, *self._ACTIVE_STATES),
        ).fetchone()
        if existing:
            return existing["id"]

        now = _now()
        cur = self._conn.execute(
            """
            INSERT INTO applications
                (job_id, status, last_updated, resume_version, cover_letter, adapter_used, notes)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (job_id, status, now, resume_version, cover_letter, adapter_used, notes),
        )
        app_id = cur.lastrowid
        self._conn.execute(
            "INSERT INTO status_history (application_id, status, changed_at, notes) VALUES (?, ?, ?, ?)",
            (app_id, status, now, notes),
        )
        self._conn.commit()
        return app_id

    def update_application_status(
        self,
        application_id: int,
        status: ApplicationStatus,
        *,
        notes: str | None = None,
    ) -> None:
        """Update application status and append a status_history row."""
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status: {status!r}. Must be one of {VALID_STATUSES}")
        now = _now()
        self._conn.execute(
            "UPDATE applications SET status = ?, last_updated = ? WHERE id = ?",
            (status, now, application_id),
        )
        self._conn.execute(
            "INSERT INTO status_history (application_id, status, changed_at, notes) VALUES (?, ?, ?, ?)",
            (application_id, status, now, notes),
        )
        self._conn.commit()

    def get_application(self, application_id: int) -> sqlite3.Row | None:
        return self._conn.execute(
            "SELECT * FROM applications WHERE id = ?", (application_id,)
        ).fetchone()

    def set_agent_approved(self, app_id: int) -> None:
        """Record that Claude has generated and approved content for this application.

        Sets agent_approved_at to the current UTC timestamp. The auto-submit sweep
        checks this before proceeding — NULL means Claude has not yet prepared the app.
        """
        self._conn.execute(
            "UPDATE applications SET agent_approved_at = ? WHERE id = ?",
            (datetime.now(timezone.utc).isoformat(), app_id),
        )
        self._conn.commit()

    def save_quality_grades(self, app_id: int, grades: dict) -> None:
        """Persist application quality grades (summary + cover letter grader results)."""
        self._conn.execute(
            "UPDATE applications SET quality_grades_json = ? WHERE id = ?",
            (json.dumps(grades), app_id),
        )
        self._conn.commit()

    def set_application_blocked(
        self, app_id: int, from_state: str, reason: str
    ) -> None:
        """Transition an application to ats_blocked, recording where it came from."""
        self._conn.execute(
            """UPDATE applications
               SET state = 'ats_blocked',
                   blocked_from_state = ?,
                   blocked_at = ?,
                   block_reason = ?
               WHERE id = ?""",
            (from_state, datetime.now(timezone.utc).isoformat(), reason[:500], app_id),
        )
        self._conn.commit()

    def reset_application_from_blocked(self, app_id: int) -> str | None:
        """Reset an ats_blocked application to its pre-block state.

        Returns the target state string, or None if blocked_from_state is unset.
        """
        row = self._conn.execute(
            "SELECT blocked_from_state FROM applications WHERE id = ?", (app_id,)
        ).fetchone()
        if not row or not row["blocked_from_state"]:
            return None
        target = row["blocked_from_state"]
        self._conn.execute(
            "UPDATE applications"
            " SET state = ?, blocked_from_state = NULL, blocked_at = NULL, block_reason = NULL"
            " WHERE id = ?",
            (target, app_id),
        )
        self._conn.commit()
        return target

    def get_submit_attempt_count(self, app_id: int) -> int:
        """Return the current submit_attempt_count for an application."""
        row = self._conn.execute(
            "SELECT submit_attempt_count FROM applications WHERE id = ?", (app_id,)
        ).fetchone()
        return row["submit_attempt_count"] if row else 0

    def increment_submit_attempt(self, app_id: int, backoff_minutes: int) -> int:
        """Increment submit_attempt_count, set next_submit_after. Returns new count."""
        next_after = (
            datetime.utcnow() + timedelta(minutes=backoff_minutes)
        ).isoformat()
        self._conn.execute(
            "UPDATE applications"
            " SET submit_attempt_count = submit_attempt_count + 1, next_submit_after = ?"
            " WHERE id = ?",
            (next_after, app_id),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT submit_attempt_count FROM applications WHERE id = ?", (app_id,)
        ).fetchone()
        return row["submit_attempt_count"]

    def reset_submit_failed(self, app_id: int) -> None:
        """Reset submit_failed → awaiting_approval and clear attempt counter + backoff."""
        self._conn.execute(
            "UPDATE applications"
            " SET state = 'awaiting_approval', submit_attempt_count = 0, next_submit_after = NULL"
            " WHERE id = ?",
            (app_id,),
        )
        self._conn.commit()

    def get_pending_applications(self) -> list[sqlite3.Row]:
        """Return applications not yet in a terminal state (rejected/offer)."""
        return self._conn.execute(
            "SELECT * FROM applications WHERE status NOT IN ('rejected', 'offer') ORDER BY last_updated ASC"
        ).fetchall()

    def get_status_history(self, application_id: int) -> list[sqlite3.Row]:
        return self._conn.execute(
            "SELECT * FROM status_history WHERE application_id = ? ORDER BY changed_at ASC",
            (application_id,),
        ).fetchall()

    def get_application_by_thread_id(self, thread_id: str) -> sqlite3.Row | None:
        """Return an application linked to this Gmail thread_id, or None."""
        return self._conn.execute(
            "SELECT * FROM applications WHERE gmail_thread_id = ?", (thread_id,)
        ).fetchone()

    def get_all_applications(self) -> list[sqlite3.Row]:
        """Return all application rows (id + full row). Used by the email monitor
        to reverse hashed +alias tags without a dedicated lookup column."""
        return self._conn.execute("SELECT * FROM applications").fetchall()

    def update_application_email_status(
        self,
        app_id: int,
        gmail_thread_id: str | None,
        email_status: str,
        last_email_at: str,
    ) -> None:
        """Update email-related fields on an application row."""
        self._conn.execute(
            """
            UPDATE applications
            SET gmail_thread_id = COALESCE(?, gmail_thread_id),
                email_status    = ?,
                last_email_at   = ?
            WHERE id = ?
            """,
            (gmail_thread_id, email_status, last_email_at, app_id),
        )
        self._conn.commit()

    def get_needs_input_applications(self) -> list[sqlite3.Row]:
        """Return application rows in state 'needs_input', joined with job data."""
        return self._conn.execute(
            """
            SELECT a.id, a.job_id, j.apply_url
            FROM applications a
            JOIN jobs j ON a.job_id = j.id
            WHERE a.state = 'needs_input'
            ORDER BY a.id ASC
            """
        ).fetchall()

    def get_awaiting_approval_applications(self) -> list[sqlite3.Row]:
        """Return awaiting_approval applications that are past their backoff window."""
        now = datetime.utcnow().isoformat()
        return self._conn.execute(
            """
            SELECT a.id, a.job_id, a.cover_letter, a.submitted_form_json, a.tailored_cv_json,
                   j.apply_url, j.source, j.ats_type, j.title, j.company
            FROM applications a
            JOIN jobs j ON a.job_id = j.id
            WHERE a.state = 'awaiting_approval'
              AND (a.next_submit_after IS NULL OR a.next_submit_after <= ?)
            ORDER BY a.id
            """,
            (now,),
        ).fetchall()

    def get_stalled_pending_applications(self) -> list[sqlite3.Row]:
        """Return applications stuck at 'pending' state.

        These arise when ATSMaintenanceError fires during get_form() — the runner
        returns 'skipped' without advancing state, but get_applicable_jobs() then
        filters the job out (it already has an application row).  The retry loop
        must pick these up directly rather than waiting for a new application row.
        """
        return self._conn.execute(
            """
            SELECT a.id, a.job_id, j.apply_url
            FROM applications a
            JOIN jobs j ON a.job_id = j.id
            WHERE a.state = 'pending'
            ORDER BY a.id ASC
            """
        ).fetchall()

    def get_stalled_form_fetched_applications(self) -> list[sqlite3.Row]:
        """Return applications stuck at 'form_fetched' state.

        These arise when the runner crashes or is interrupted after get_form() but
        before answer resolution completes.  get_applicable_jobs() filters the job
        out (active application exists), so the retry loop must pick them up directly.
        """
        return self._conn.execute(
            """
            SELECT a.id, a.job_id, j.apply_url
            FROM applications a
            JOIN jobs j ON a.job_id = j.id
            WHERE a.state = 'form_fetched'
            ORDER BY a.id ASC
            """
        ).fetchall()

    def update_application_state(
        self,
        application_id: int,
        new_state: ApplicationState,
        *,
        external_id: str | None = None,
        adapter: str | None = None,
    ) -> None:
        """Advance application to new_state. Raises ValueError on invalid transition.

        Optionally persists external_id and adapter name (used when state = submitted).
        """
        if new_state not in VALID_APPLICATION_STATES:
            raise ValueError(f"Unknown application state: {new_state!r}")
        row = self._conn.execute(
            "SELECT state FROM applications WHERE id = ?", (application_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"Application {application_id} not found")
        current = row["state"] if row["state"] else "pending"
        if new_state not in _STATE_TRANSITIONS.get(current, set()):
            raise ValueError(
                f"Invalid state transition: {current!r} → {new_state!r}"
            )
        now = _now()
        if new_state == "submitted":
            self._conn.execute(
                "UPDATE applications SET state = ?, last_updated = ?, applied_at = COALESCE(applied_at, ?)"
                " WHERE id = ?",
                (new_state, now, now, application_id),
            )
        else:
            self._conn.execute(
                "UPDATE applications SET state = ?, last_updated = ?"
                " WHERE id = ?",
                (new_state, now, application_id),
            )
        if external_id is not None:
            self._conn.execute(
                "UPDATE applications SET external_id = ? WHERE id = ?",
                (external_id, application_id),
            )
        if adapter is not None:
            self._conn.execute(
                "UPDATE applications SET adapter = ? WHERE id = ?",
                (adapter, application_id),
            )
        self._conn.commit()

    def force_application_state(
        self,
        application_id: int,
        new_state: ApplicationState,
        notes: str | None = None,
    ) -> None:
        """Force-set an application to any valid state, bypassing the DAG.

        Used for manual dashboard overrides. Still writes to status_history.
        """
        if new_state not in VALID_APPLICATION_STATES:
            raise ValueError(f"Unknown application state: {new_state!r}")
        now = _now()
        self._conn.execute(
            "UPDATE applications SET state = ?, last_updated = ? WHERE id = ?",
            (new_state, now, application_id),
        )
        self._conn.execute(
            "INSERT INTO status_history (application_id, status, changed_at, notes)"
            " VALUES (?, ?, ?, ?)",
            (application_id, new_state, now, notes or "manual override"),
        )
        self._conn.commit()

    # ── Interview round CRUD ──────────────────────────────────────────

    def save_interview_round(self, application_id: int, data: dict) -> int:
        """Insert a new interview round. Returns the new row id."""
        now = _now()
        cur = self._conn.execute(
            """
            INSERT INTO interview_rounds
                (application_id, round_number, interview_type, scheduled_at,
                 interviewer_name, interviewer_role, status, outcome, feedback,
                 created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                application_id,
                data.get("round_number", 1),
                data.get("interview_type"),
                data.get("scheduled_at"),
                data.get("interviewer_name"),
                data.get("interviewer_role"),
                data.get("status", "scheduled"),
                data.get("outcome"),
                data.get("feedback"),
                now,
                now,
            ),
        )
        self._conn.commit()
        return cur.lastrowid

    def get_interview_rounds(self, application_id: int) -> list[sqlite3.Row]:
        """Return all interview rounds for an application, ordered by round number."""
        return self._conn.execute(
            "SELECT * FROM interview_rounds WHERE application_id = ?"
            " ORDER BY round_number ASC, id ASC",
            (application_id,),
        ).fetchall()

    def update_interview_round(self, round_id: int, data: dict) -> None:
        """Update only the fields present in data, plus updated_at."""
        allowed = {
            "round_number", "interview_type", "scheduled_at",
            "interviewer_name", "interviewer_role", "status", "outcome", "feedback",
        }
        fields = {k: v for k, v in data.items() if k in allowed}
        if not fields:
            return
        set_clause = ", ".join(f"{k} = ?" for k in fields)
        values = list(fields.values()) + [_now(), round_id]
        self._conn.execute(
            f"UPDATE interview_rounds SET {set_clause}, updated_at = ? WHERE id = ?",  # noqa: S608
            values,
        )
        self._conn.commit()

    def delete_interview_round(self, round_id: int) -> None:
        """Delete a single interview round row."""
        self._conn.execute("DELETE FROM interview_rounds WHERE id = ?", (round_id,))
        self._conn.commit()

    def save_blocked_questions(
        self,
        application_id: int,
        job_id: int,
        questions: list[dict],
    ) -> None:
        """Persist a list of blocked question dicts to blocked_questions.

        Each dict must have: question_label, field_type, required.
        Optional keys: options_json, suggested_answer.
        """
        for q in questions:
            self._conn.execute(
                """
                INSERT INTO blocked_questions
                    (application_id, job_id, question_label, field_type,
                     required, options_json, suggested_answer, reasoning)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    application_id,
                    job_id,
                    q["question_label"],
                    q["field_type"],
                    int(q.get("required", True)),
                    q.get("options_json"),
                    q.get("suggested_answer"),
                    q.get("reasoning"),
                ),
            )
        self._conn.commit()

    def get_blocked_questions(self, application_id: int) -> list[sqlite3.Row]:
        """Return all blocked questions for an application."""
        return self._conn.execute(
            "SELECT * FROM blocked_questions WHERE application_id = ?"
            " ORDER BY id ASC",
            (application_id,),
        ).fetchall()

    def get_unresolved_blocked_questions(self, app_id: int) -> list[sqlite3.Row]:
        """Return all pending blocked questions for app_id."""
        return self._conn.execute(
            """
            SELECT bq.*
            FROM blocked_questions bq
            WHERE bq.application_id = ?
              AND bq.status = 'pending'
            """,
            (app_id,),
        ).fetchall()

    def save_application_audit(
        self,
        application_id: int,
        filled_form: "FilledForm",  # type: ignore[name-defined]
        tailored_cv: dict | None,
    ) -> None:
        """Persist submitted form answers (with resolution metadata) and tailored CV JSON."""
        from envoy.ats.schemas import FilledForm  # noqa: F401 — circular import guard

        answers_data = [
            {
                "name": a.name,
                "value": a.value,
                "source": a.source,
                "confidence": a.confidence,
            }
            for a in filled_form.answers
        ]
        form_json = json.dumps({"answers": answers_data})
        cv_json = json.dumps(tailored_cv) if tailored_cv is not None else None

        self._conn.execute(
            "UPDATE applications SET submitted_form_json = ?, tailored_cv_json = ? WHERE id = ?",
            (form_json, cv_json, application_id),
        )
        self._conn.commit()
