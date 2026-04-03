"""
SQLite-backed application tracker.

Tables:
    jobs             — discovered job listings
    applications     — application records per job
    status_history   — audit trail of status transitions

Default database location: ~/.job-agent/tracker.db
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_DEFAULT_DB = Path.home() / ".job-agent" / "tracker.db"

ApplicationStatus = str  # "discovered" | "applied" | "rejected" | "responded" | "interviewing" | "offer"
VALID_STATUSES = {"discovered", "applied", "rejected", "responded", "interviewing", "offer"}

_DDL = """
CREATE TABLE IF NOT EXISTS jobs (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    source        TEXT NOT NULL,
    external_id   TEXT NOT NULL,
    title         TEXT,
    company       TEXT,
    location      TEXT,
    url           TEXT,
    apply_url     TEXT,
    ats_type      TEXT,
    salary_min    INTEGER,
    salary_max    INTEGER,
    description   TEXT,
    raw_json      TEXT,
    discovered_at TEXT NOT NULL,
    score         REAL,
    UNIQUE (source, external_id)
);

CREATE TABLE IF NOT EXISTS applications (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id         INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    status         TEXT NOT NULL DEFAULT 'discovered',
    applied_at     TEXT,
    last_updated   TEXT NOT NULL,
    resume_version TEXT,
    cover_letter   TEXT,
    adapter_used   TEXT,
    notes          TEXT
);

CREATE TABLE IF NOT EXISTS status_history (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    application_id INTEGER NOT NULL REFERENCES applications(id) ON DELETE CASCADE,
    status         TEXT NOT NULL,
    changed_at     TEXT NOT NULL,
    notes          TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class DatabaseTracker:
    """Manages job and application records in a local SQLite database."""

    def __init__(self, db_path: Path | None = None) -> None:
        path = Path(db_path) if db_path else _DEFAULT_DB
        path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._create_tables()

    def close(self) -> None:
        self._conn.close()

    def __enter__(self) -> "DatabaseTracker":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Schema
    # ------------------------------------------------------------------

    def _create_tables(self) -> None:
        self._conn.executescript(_DDL)
        self._conn.commit()

    # ------------------------------------------------------------------
    # Jobs
    # ------------------------------------------------------------------

    def upsert_job(
        self,
        source: str,
        external_id: str,
        *,
        title: str | None = None,
        company: str | None = None,
        location: str | None = None,
        url: str | None = None,
        apply_url: str | None = None,
        ats_type: str | None = None,
        salary_min: int | None = None,
        salary_max: int | None = None,
        description: str | None = None,
        raw_json: dict | None = None,
        score: float | None = None,
    ) -> int:
        """Insert or update a job listing. Returns the job id."""
        now = _now()
        raw = json.dumps(raw_json) if raw_json is not None else None
        cur = self._conn.execute(
            """
            INSERT INTO jobs
                (source, external_id, title, company, location, url, apply_url,
                 ats_type, salary_min, salary_max, description, raw_json, discovered_at, score)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source, external_id) DO UPDATE SET
                title        = excluded.title,
                company      = excluded.company,
                location     = excluded.location,
                url          = excluded.url,
                apply_url    = excluded.apply_url,
                ats_type     = excluded.ats_type,
                salary_min   = excluded.salary_min,
                salary_max   = excluded.salary_max,
                description  = excluded.description,
                raw_json     = excluded.raw_json,
                score        = excluded.score
            """,
            (source, external_id, title, company, location, url, apply_url,
             ats_type, salary_min, salary_max, description, raw, now, score),
        )
        self._conn.commit()
        if cur.lastrowid:
            return cur.lastrowid
        row = self._conn.execute(
            "SELECT id FROM jobs WHERE source = ? AND external_id = ?",
            (source, external_id),
        ).fetchone()
        return row["id"]

    def get_job(self, job_id: int) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()

    # ------------------------------------------------------------------
    # Applications
    # ------------------------------------------------------------------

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
        """Create a new application record. Returns the application id."""
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status: {status!r}. Must be one of {VALID_STATUSES}")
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
