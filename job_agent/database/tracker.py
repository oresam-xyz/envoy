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
    score_breakdown   TEXT,       -- JSON ScoringResult breakdown
    disqualified      INTEGER NOT NULL DEFAULT 0,
    disqualify_reason TEXT,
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

    # ------------------------------------------------------------------
    # Companies (Phase 2.1)
    # ------------------------------------------------------------------

    def upsert_company(self, company_data: dict) -> int:
        """Insert or update a company record. Returns the company id.

        company_data must include 'name' and 'normalised_name'. The 'id' key
        is ignored (caller should exclude it via model_dump(exclude={'id'})).

        When domain is not None, conflicts on the UNIQUE domain constraint
        trigger an update of all non-key fields. Domain-less companies always
        insert as new rows (SQLite treats each NULL as distinct).
        """
        data = {k: v for k, v in company_data.items() if k != "id"}

        # Serialise list/dict fields to JSON strings
        for key in ("aliases", "investors", "data_sources"):
            val = data.get(key)
            if val is not None and not isinstance(val, str):
                data[key] = json.dumps(val)
        if "raw_json" in data and not isinstance(data["raw_json"], str):
            data["raw_json"] = json.dumps(data.get("raw_json") or {})

        # Coerce booleans to integers for SQLite
        for key in ("layoff_flag", "blacklisted", "previously_applied"):
            if key in data and isinstance(data[key], bool):
                data[key] = int(data[key])

        cols = list(data.keys())
        placeholders = ", ".join("?" for _ in cols)
        updates = ", ".join(f"{c} = excluded.{c}" for c in cols if c not in ("name", "normalised_name", "domain"))
        sql = (
            f"INSERT INTO companies ({', '.join(cols)}) VALUES ({placeholders})"
            f" ON CONFLICT(domain) DO UPDATE SET {updates}"
        )
        cur = self._conn.execute(sql, list(data.values()))
        self._conn.commit()
        if cur.lastrowid:
            return cur.lastrowid
        # lastrowid is 0 on a no-op upsert — fetch the existing id
        domain = data.get("domain")
        normalised = data.get("normalised_name")
        if domain:
            row = self._conn.execute(
                "SELECT id FROM companies WHERE domain = ?", (domain,)
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT id FROM companies WHERE normalised_name = ? ORDER BY id ASC LIMIT 1",
                (normalised,),
            ).fetchone()
        return row["id"]

    def get_company_by_domain(self, domain: str) -> sqlite3.Row | None:
        """Return the company row matching domain, or None."""
        return self._conn.execute(
            "SELECT * FROM companies WHERE domain = ?", (domain,)
        ).fetchone()

    def get_company_by_normalised_name(self, normalised_name: str) -> sqlite3.Row | None:
        """Return the first company row matching normalised_name, or None."""
        return self._conn.execute(
            "SELECT * FROM companies WHERE normalised_name = ? ORDER BY id ASC LIMIT 1",
            (normalised_name,),
        ).fetchone()

    def get_job_by_dedup_hash(self, dedup_hash: str) -> sqlite3.Row | None:
        """Return the job row matching dedup_hash, or None."""
        return self._conn.execute(
            "SELECT * FROM jobs WHERE dedup_hash = ?", (dedup_hash,)
        ).fetchone()

    def update_job_dedup_hash(
        self, job_id: int, dedup_hash: str, company_id: int | None
    ) -> None:
        """Set dedup_hash and company_id on an existing job row."""
        self._conn.execute(
            "UPDATE jobs SET dedup_hash = ?, company_id = ? WHERE id = ?",
            (dedup_hash, company_id, job_id),
        )
        self._conn.commit()

    def update_job_score(
        self,
        job_id: int,
        score: float,
        score_breakdown: dict,
        disqualified: bool,
        disqualify_reason: str | None,
    ) -> None:
        """Write scoring results to the jobs row. Owned by the scorer — never
        touched by the upsert path."""
        self._conn.execute(
            "UPDATE jobs SET score=?, score_breakdown=?, disqualified=?, disqualify_reason=? WHERE id=?",
            (score, json.dumps(score_breakdown), int(disqualified), disqualify_reason, job_id),
        )
        self._conn.commit()

    def update_company_match_score(self, company_id: int, score: float) -> None:
        """Raise company_match_score to *score* if it is the highest seen so far."""
        self._conn.execute(
            "UPDATE companies SET company_match_score = MAX(COALESCE(company_match_score, 0.0), ?) WHERE id=?",
            (score, company_id),
        )
        self._conn.commit()

    def get_jobs_for_scoring(self) -> list[sqlite3.Row]:
        """Return all non-disqualified jobs with a company_id, joined to companies.

        Column aliases avoid collisions between jobs.company (text) and the
        company object fields.
        """
        return self._conn.execute(
            """
            SELECT j.*, c.glassdoor_rating, c.glassdoor_review_count, c.layoff_flag,
                   c.layoff_date, c.layoff_size, c.headcount_trend, c.funding_stage,
                   c.last_funding_date, c.eng_salary_p50, c.blacklisted, c.blacklist_reason,
                   c.previously_applied, c.previous_application_outcome, c.data_sources,
                   c.id AS company_obj_id,
                   c.name AS company_obj_name,
                   c.domain AS company_obj_domain
            FROM jobs j JOIN companies c ON j.company_id = c.id
            WHERE j.disqualified = 0
            ORDER BY j.discovered_at DESC
            """
        ).fetchall()

    def update_company_board_token(
        self, company_id: int, ats_type: str, board_token: str
    ) -> None:
        """Merge ``{ats_type}_slug`` into the company's raw_json field.

        For example, a Greenhouse URL with slug "stripe" results in
        ``raw_json["greenhouse_slug"] = "stripe"`` without touching other keys.
        """
        row = self._conn.execute(
            "SELECT raw_json FROM companies WHERE id = ?", (company_id,)
        ).fetchone()
        raw: dict = json.loads(row["raw_json"]) if row and row["raw_json"] else {}
        raw[f"{ats_type}_slug"] = board_token
        self._conn.execute(
            "UPDATE companies SET raw_json = ? WHERE id = ?",
            (json.dumps(raw), company_id),
        )
        self._conn.commit()
