"""
SQLite-backed application tracker.

Tables:
    jobs             — discovered job listings
    applications     — application records per job
    status_history   — audit trail of status transitions

Default database location: ~/.envoy/tracker.db
"""

from __future__ import annotations

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

_DEFAULT_DB = Path(os.environ.get("ENVOY_DB_PATH", str(Path.home() / ".envoy" / "tracker.db")))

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
}
_STATE_TRANSITIONS: dict[str, set[str]] = {
    "pending":              {"form_fetched", "unknown_ats", "rejected"},
    "form_fetched":         {"needs_input", "ready_to_submit"},
    "needs_input":          {"ready_to_submit", "form_fetched"},
    "ready_to_submit":      {"submitted", "awaiting_approval"},
    "awaiting_approval":    {"submitted", "rejected"},
    "submitted":            {"rejected", "interview_scheduled", "assessment_sent", "offer_received"},
    "assessment_sent":      {"rejected", "interview_scheduled"},
    "interview_scheduled":  {"rejected", "offer_received"},
    "unknown_ats":          {"rejected"},
}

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
    status            TEXT NOT NULL DEFAULT 'active',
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

CREATE TABLE IF NOT EXISTS location_compat_cache (
    job_location    TEXT NOT NULL,
    candidate_hash  TEXT NOT NULL,
    compatible      INTEGER NOT NULL,   -- 1 = within commuting distance, 0 = too far
    cached_at       TEXT NOT NULL,
    PRIMARY KEY (job_location, candidate_hash)
);

CREATE TABLE IF NOT EXISTS llm_score_cache (
    job_id          INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    candidate_hash  TEXT NOT NULL,
    adjustment      REAL NOT NULL,      -- one of {-0.10, -0.05, 0.00, +0.05, +0.10}
    reasoning       TEXT,               -- one-sentence LLM explanation
    cached_at       TEXT NOT NULL,
    PRIMARY KEY (job_id, candidate_hash)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class DatabaseTracker:
    """Manages job and application records in a local SQLite database."""

    def __init__(self, db_path: Path | None = None) -> None:
        self.path = Path(db_path) if db_path else _DEFAULT_DB
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA foreign_keys = ON")
        self._conn.execute("PRAGMA journal_mode = WAL")
        self._conn.execute("PRAGMA synchronous = NORMAL")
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
        remote: bool = False,
        url: str | None = None,
        apply_url: str | None = None,
        ats_type: str | None = None,
        salary_min: int | None = None,
        salary_max: int | None = None,
        salary_currency: str | None = None,
        description: str | None = None,
        raw_json: dict | None = None,
        score: float | None = None,
        posted_at: str | None = None,
        role_type: str = "unknown",
        day_rate: int | None = None,
        contract_length: str | None = None,
        inside_ir35: bool | None = None,
        salary_period: str | None = None,
    ) -> int:
        """Insert or update a job listing. Returns the job id."""
        now = _now()
        raw = json.dumps(raw_json) if raw_json is not None else None
        _inside_ir35 = None if inside_ir35 is None else int(inside_ir35)
        cur = self._conn.execute(
            """
            INSERT INTO jobs
                (source, external_id, title, company, location, remote, url, apply_url,
                 ats_type, salary_min, salary_max, salary_currency,
                 description, raw_json, discovered_at, score, posted_at,
                 role_type, day_rate, contract_length, inside_ir35, salary_period)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source, external_id) DO UPDATE SET
                title           = excluded.title,
                company         = excluded.company,
                location        = excluded.location,
                remote          = excluded.remote,
                url             = excluded.url,
                apply_url       = excluded.apply_url,
                ats_type        = excluded.ats_type,
                salary_min      = excluded.salary_min,
                salary_max      = excluded.salary_max,
                salary_currency = excluded.salary_currency,
                description     = excluded.description,
                raw_json        = excluded.raw_json,
                score           = COALESCE(excluded.score, jobs.score),
                posted_at       = excluded.posted_at,
                role_type       = excluded.role_type,
                day_rate        = excluded.day_rate,
                contract_length = excluded.contract_length,
                inside_ir35     = excluded.inside_ir35,
                salary_period   = excluded.salary_period
            """,
            (source, external_id, title, company, location, int(remote), url, apply_url,
             ats_type, salary_min, salary_max, salary_currency,
             description, raw, now, score, posted_at,
             role_type, day_rate, contract_length, _inside_ir35, salary_period),
        )
        self._conn.commit()
        # Always SELECT — lastrowid is unreliable for upserts that hit the
        # UPDATE path (SQLite returns the previous INSERT's rowid, not the
        # updated row's id).
        row = self._conn.execute(
            "SELECT id FROM jobs WHERE source = ? AND external_id = ?",
            (source, external_id),
        ).fetchone()
        return row["id"]

    def update_job_role_type(
        self,
        job_id: int,
        role_type: str,
        day_rate: int | None = None,
        contract_length: str | None = None,
        inside_ir35: bool | None = None,
    ) -> None:
        """Update contract classification fields on an existing job row."""
        _ir35 = None if inside_ir35 is None else int(inside_ir35)
        self._conn.execute(
            "UPDATE jobs SET role_type=?, day_rate=?, contract_length=?, inside_ir35=? WHERE id=?",
            (role_type, day_rate, contract_length, _ir35, job_id),
        )
        self._conn.commit()

    def get_job(self, job_id: int) -> sqlite3.Row | None:
        return self._conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()

    def get_jobs_in_window(
        self, company_id: int, posted_at_iso: str, window_days: int = 7
    ) -> list[sqlite3.Row]:
        """Return canonical jobs for company_id with posted_at within ±window_days.

        Only returns rows that are themselves canonical (canonical_job_id IS NULL)
        so we never chain deferred-to jobs.
        """
        return self._conn.execute(
            """
            SELECT id, source, title, posted_at, canonical_job_id
            FROM jobs
            WHERE company_id = ?
              AND posted_at BETWEEN date(?, ?) AND date(?, ?)
              AND canonical_job_id IS NULL
            """,
            (company_id,
             posted_at_iso, f"-{window_days} days",
             posted_at_iso, f"+{window_days} days"),
        ).fetchall()

    def mark_job_canonical_duplicate(self, job_id: int, canonical_job_id: int) -> None:
        """Mark job_id as a non-canonical duplicate of canonical_job_id."""
        self._conn.execute(
            "UPDATE jobs SET canonical_job_id = ? WHERE id = ?",
            (canonical_job_id, job_id),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Location compatibility cache
    # ------------------------------------------------------------------

    def get_location_compat(self, job_location: str, candidate_hash: str) -> bool | None:
        """Return cached compatibility result, or None if not yet cached."""
        row = self._conn.execute(
            "SELECT compatible FROM location_compat_cache "
            "WHERE job_location = ? AND candidate_hash = ?",
            (job_location, candidate_hash),
        ).fetchone()
        return bool(row["compatible"]) if row is not None else None

    def save_location_compat(self, entries: list[tuple[str, str, bool]]) -> None:
        """Persist (job_location, candidate_hash, compatible) tuples."""
        now = _now()
        self._conn.executemany(
            "INSERT OR REPLACE INTO location_compat_cache "
            "(job_location, candidate_hash, compatible, cached_at) VALUES (?, ?, ?, ?)",
            [(loc, h, int(compat), now) for loc, h, compat in entries],
        )
        self._conn.commit()

    def clear_location_compat_cache(self) -> None:
        """Delete all cached LLM location compatibility results."""
        self._conn.execute("DELETE FROM location_compat_cache")
        self._conn.commit()

    # ------------------------------------------------------------------
    # LLM score cache
    # ------------------------------------------------------------------

    def get_llm_score_cache(self, job_id: int, candidate_hash: str) -> tuple[float, str] | None:
        """Return (adjustment, reasoning) from cache, or None if not cached."""
        row = self._conn.execute(
            "SELECT adjustment, reasoning FROM llm_score_cache "
            "WHERE job_id = ? AND candidate_hash = ?",
            (job_id, candidate_hash),
        ).fetchone()
        return (row["adjustment"], row["reasoning"] or "") if row is not None else None

    def save_llm_score_cache(self, entries: list[tuple[int, str, float, str]]) -> None:
        """Persist (job_id, candidate_hash, adjustment, reasoning) tuples."""
        now = _now()
        self._conn.executemany(
            "INSERT OR REPLACE INTO llm_score_cache "
            "(job_id, candidate_hash, adjustment, reasoning, cached_at) VALUES (?, ?, ?, ?, ?)",
            [(job_id, h, adj, reason, now) for job_id, h, adj, reason in entries],
        )
        self._conn.commit()

    def clear_llm_score_cache(self) -> None:
        """Delete all cached LLM fit score results."""
        self._conn.execute("DELETE FROM llm_score_cache")
        self._conn.commit()

    # ------------------------------------------------------------------
    # Platform slug resolver
    # ------------------------------------------------------------------

    def get_platform_categories(self, platform: str) -> list[dict]:
        """Return all cached categories for a platform, or [] if none."""
        rows = self._conn.execute(
            "SELECT slug, label, category, fetched_at FROM platform_categories WHERE platform = ?",
            (platform,),
        ).fetchall()
        return [
            {
                "slug": row["slug"],
                "label": row["label"],
                "category": row["category"],
                "fetched_at": row["fetched_at"],
            }
            for row in rows
        ]

    def save_platform_categories(self, platform: str, categories: list[dict]) -> None:
        """Replace all cached categories for a platform atomically."""
        now = _now()
        self._conn.execute(
            "DELETE FROM platform_categories WHERE platform = ?", (platform,)
        )
        self._conn.executemany(
            "INSERT INTO platform_categories (platform, slug, label, category, fetched_at) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (platform, c["slug"], c["label"], c.get("category"), now)
                for c in categories
            ],
        )
        self._conn.commit()

    def get_slug_selection(self, platform: str, candidate_hash: str) -> list[str] | None:
        """Return cached selected slugs for (platform, candidate_hash), or None."""
        row = self._conn.execute(
            "SELECT slugs_json FROM platform_slug_selections "
            "WHERE platform = ? AND candidate_hash = ?",
            (platform, candidate_hash),
        ).fetchone()
        if row is None:
            return None
        import json as _json
        return _json.loads(row["slugs_json"])

    def save_slug_selection(
        self, platform: str, candidate_hash: str, slugs: list[str]
    ) -> None:
        """Persist the LLM-selected slugs for (platform, candidate_hash)."""
        import json as _json
        self._conn.execute(
            "INSERT OR REPLACE INTO platform_slug_selections "
            "(platform, candidate_hash, slugs_json, cached_at) VALUES (?, ?, ?, ?)",
            (platform, candidate_hash, _json.dumps(slugs), _now()),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Exchange rates
    # ------------------------------------------------------------------

    def get_exchange_rate(
        self, from_currency: str, to_currency: str
    ) -> tuple[float, str] | None:
        """Return (rate, fetched_at ISO string) or None if not cached."""
        row = self._conn.execute(
            "SELECT rate, fetched_at FROM exchange_rates "
            "WHERE from_currency = ? AND to_currency = ?",
            (from_currency.upper(), to_currency.upper()),
        ).fetchone()
        return (row["rate"], row["fetched_at"]) if row else None

    def save_exchange_rate(
        self, from_currency: str, to_currency: str, rate: float
    ) -> None:
        """Upsert an exchange rate, updating fetched_at to now."""
        self._conn.execute(
            """
            INSERT INTO exchange_rates (from_currency, to_currency, rate, fetched_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(from_currency, to_currency) DO UPDATE SET
                rate       = excluded.rate,
                fetched_at = excluded.fetched_at
            """,
            (from_currency.upper(), to_currency.upper(), rate, _now()),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Salary floor conversions
    # ------------------------------------------------------------------

    def get_salary_floor_conversions(self) -> dict[str, tuple[float, str]]:
        """Return {target_currency: (converted_amount, computed_at ISO string)}."""
        rows = self._conn.execute(
            "SELECT target_currency, converted_amount, computed_at "
            "FROM salary_floor_conversions"
        ).fetchall()
        return {r["target_currency"]: (r["converted_amount"], r["computed_at"]) for r in rows}

    def save_salary_floor_conversions(self, conversions: dict[str, float]) -> None:
        """Upsert {target_currency: amount}, stamping computed_at to now."""
        now = _now()
        for currency, amount in conversions.items():
            self._conn.execute(
                """
                INSERT INTO salary_floor_conversions
                    (target_currency, converted_amount, computed_at)
                VALUES (?, ?, ?)
                ON CONFLICT(target_currency) DO UPDATE SET
                    converted_amount = excluded.converted_amount,
                    computed_at      = excluded.computed_at
                """,
                (currency.upper(), amount, now),
            )
        self._conn.commit()

    def get_distinct_job_currencies(self) -> list[str]:
        """Return all distinct non-null currency codes found in the jobs table."""
        rows = self._conn.execute(
            "SELECT DISTINCT salary_currency FROM jobs WHERE salary_currency IS NOT NULL"
        ).fetchall()
        return [r["salary_currency"].upper() for r in rows if r["salary_currency"]]

    def clear_salary_floor_conversions(self) -> None:
        """Delete all stored floor conversions (called when salary_currency changes)."""
        self._conn.execute("DELETE FROM salary_floor_conversions")
        self._conn.commit()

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
        trigger an update of all non-key fields.

        When domain is None but normalised_name is non-empty, we check for an
        existing row by normalised_name first and UPDATE it in-place rather than
        inserting. This prevents duplicate rows for recruiter placeholder companies
        (e.g. "Hire Resolve") that appear across many jobs with no discoverable domain.
        """
        data = {k: v for k, v in company_data.items() if k != "id"}

        # Serialise list/dict fields to JSON strings
        for key in ("aliases", "investors", "data_sources", "risk_signals"):
            val = data.get(key)
            if val is not None and not isinstance(val, str):
                data[key] = json.dumps(val)
        if "raw_json" in data and not isinstance(data["raw_json"], str):
            data["raw_json"] = json.dumps(data.get("raw_json") or {})

        # Coerce booleans to integers for SQLite
        for key in ("layoff_flag", "blacklisted", "previously_applied"):
            if key in data and isinstance(data[key], bool):
                data[key] = int(data[key])

        # When domain is absent, use normalised_name to prevent duplicate rows.
        # SQLite treats each NULL as distinct for UNIQUE constraints, so the
        # ON CONFLICT(domain) clause never fires — we must check manually.
        normalised = data.get("normalised_name")
        if not data.get("domain") and normalised:
            existing = self._conn.execute(
                "SELECT id FROM companies WHERE normalised_name = ? ORDER BY id ASC LIMIT 1",
                (normalised,),
            ).fetchone()
            if existing:
                update_cols = [c for c in data if c not in ("name", "normalised_name", "domain")]
                if update_cols:
                    set_clause = ", ".join(f"{c} = ?" for c in update_cols)
                    self._conn.execute(
                        f"UPDATE companies SET {set_clause} WHERE id = ?",
                        [data[c] for c in update_cols] + [existing["id"]],
                    )
                    self._conn.commit()
                return existing["id"]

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

    # ------------------------------------------------------------------
    # Company enrichment history — Phase 2.2c
    # ------------------------------------------------------------------

    def log_enrichment_run(
        self,
        company_id: int,
        provider: str,
        success: bool,
        signals_found: int | None = None,
        fields_updated: list[str] | None = None,
        error: str | None = None,
        duration_ms: int | None = None,
    ) -> None:
        """Append one row to company_enrichment_history for a completed provider run."""
        self._conn.execute(
            """
            INSERT INTO company_enrichment_history
                (company_id, provider, success, signals_found, fields_updated, error, duration_ms)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                company_id,
                provider,
                int(success),
                signals_found,
                json.dumps(fields_updated) if fields_updated is not None else None,
                error,
                duration_ms,
            ),
        )
        self._conn.commit()

    def get_enrichment_history(self, company_id: int) -> list[sqlite3.Row]:
        """Return all enrichment history rows for a company, newest first."""
        return self._conn.execute(
            "SELECT * FROM company_enrichment_history "
            "WHERE company_id = ? ORDER BY ran_at DESC",
            (company_id,),
        ).fetchall()

    # ------------------------------------------------------------------
    # Wellfound slug cache
    # ------------------------------------------------------------------

    def get_wellfound_slug(self, search_term: str) -> str | None:
        """Return the cached Wellfound role slug for a search term, or None."""
        try:
            row = self._conn.execute(
                "SELECT slug FROM wellfound_role_slugs WHERE search_term = ?",
                (search_term.lower(),),
            ).fetchone()
            return row["slug"] if row else None
        except Exception:
            return None

    def set_wellfound_slug(self, search_term: str, slug: str) -> None:
        """Cache a Wellfound role slug for a search term."""
        try:
            self._conn.execute(
                """INSERT INTO wellfound_role_slugs (search_term, slug, cached_at)
                   VALUES (?, ?, datetime('now'))
                   ON CONFLICT(search_term) DO UPDATE SET slug = excluded.slug,
                       cached_at = datetime('now')""",
                (search_term.lower(), slug),
            )
            self._conn.commit()
        except Exception:
            pass

    def get_companies_needing_contact(self, source: str) -> list[sqlite3.Row]:
        """Companies with ≥1 job from the given source but no recruiter_email set."""
        return self._conn.execute(
            """
            SELECT DISTINCT c.*
            FROM companies c
            JOIN jobs j ON j.company_id = c.id
            WHERE j.source = ?
              AND (c.recruiter_email IS NULL OR c.recruiter_email = '')
            """,
            (source,),
        ).fetchall()

    def get_hn_job_raw(self, company_id: int) -> dict:
        """Return raw_json dict from the most recent HN job for this company."""
        import json
        row = self._conn.execute(
            """
            SELECT raw_json FROM jobs
            WHERE source = 'hn_who_is_hiring' AND company_id = ?
            ORDER BY discovered_at DESC LIMIT 1
            """,
            (company_id,),
        ).fetchone()
        if row and row["raw_json"]:
            return json.loads(row["raw_json"])
        return {}

    def get_job_by_dedup_hash(self, dedup_hash: str) -> sqlite3.Row | None:
        """Return the job row matching dedup_hash, or None."""
        return self._conn.execute(
            "SELECT * FROM jobs WHERE dedup_hash = ?", (dedup_hash,)
        ).fetchone()

    def get_external_ids_by_source(self, source: str) -> set[str]:
        """Return the set of all external_ids stored for a given source adapter."""
        rows = self._conn.execute(
            "SELECT external_id FROM jobs WHERE source = ?", (source,)
        ).fetchall()
        return {r["external_id"] for r in rows}

    _EMAIL_ALERT_BUMP = 0.05

    def mark_via_email_alert(self, job_id: int) -> None:
        """Set via_email_alert = 1 and apply a score bump if not already marked.

        Idempotent — calling twice does not double-bump the score.
        """
        self._conn.execute(
            """
            UPDATE jobs
               SET via_email_alert = 1,
                   score = CASE
                       WHEN via_email_alert = 0 AND score IS NOT NULL
                       THEN MIN(1.0, score + :bump)
                       ELSE score
                   END
             WHERE id = :job_id
            """,
            {"job_id": job_id, "bump": self._EMAIL_ALERT_BUMP},
        )
        self._conn.commit()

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
        status: str,
        disqualify_reason: str | None,
        *,
        scored_at: bool = False,
        score_candidate_hash: str | None = None,
    ) -> None:
        """Write scoring results to the jobs row.

        If scored_at=True, also writes the current timestamp to scored_at.
        score_candidate_hash records which candidate state produced this score.
        """
        is_disqualified = 1 if disqualify_reason else 0
        if scored_at:
            self._conn.execute(
                "UPDATE jobs SET score=?, score_breakdown=?, status=?, disqualify_reason=?, "
                "disqualified=?, scored_at=datetime('now'), score_candidate_hash=? WHERE id=?",
                (score, json.dumps(score_breakdown), status, disqualify_reason,
                 is_disqualified, score_candidate_hash, job_id),
            )
        else:
            self._conn.execute(
                "UPDATE jobs SET score=?, score_breakdown=?, status=?, disqualify_reason=?, disqualified=? WHERE id=?",
                (score, json.dumps(score_breakdown), status, disqualify_reason, is_disqualified, job_id),
            )
        self._conn.commit()

    def update_job_tags(self, job_id: int, tags: list[str]) -> None:
        """Persist LLM-extracted skill tags for a job. Overwrites any existing value."""
        self._conn.execute(
            "UPDATE jobs SET tags = ? WHERE id = ?",
            (json.dumps(tags), job_id),
        )
        self._conn.commit()

    def update_job_ats_type(self, job_id: int, apply_url: str, ats_type: str) -> None:
        """Update the resolved apply URL and ATS type for a job.

        Called by ApplicationRunner after lazy-resolving an opaque redirect URL
        (e.g. remoteok.com/l/{id}) into the real employer ATS URL.
        """
        self._conn.execute(
            "UPDATE jobs SET apply_url = ?, ats_type = ? WHERE id = ?",
            (apply_url, ats_type, job_id),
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

        Jobs disqualified solely for location_mismatch are included so that
        rescore_all() can re-evaluate them via the LLM geo-resolver (which handles
        cases like "Western Cape" being compatible with candidate location "Cape Town").

        Column aliases avoid collisions between jobs.company (text) and the
        company object fields.
        """
        return self._conn.execute(
            """
            SELECT j.*, c.glassdoor_rating, c.glassdoor_review_count, c.layoff_flag,
                   c.layoff_date, c.layoff_size, c.headcount_trend, c.funding_stage,
                   c.last_funding_date, c.eng_salary_p50, c.blacklisted, c.blacklist_reason,
                   c.previously_applied, c.previous_application_outcome, c.data_sources,
                   c.risk_signals,
                   c.id AS company_obj_id,
                   c.name AS company_obj_name,
                   c.domain AS company_obj_domain
            FROM jobs j LEFT JOIN companies c ON j.company_id = c.id
            WHERE (j.status != 'disqualified' OR j.disqualify_reason = 'location_mismatch')
            ORDER BY j.discovered_at DESC
            """
        ).fetchall()

    def get_source_health(self, min_match_score: float, min_sample: int = 100) -> list[dict]:
        """Return per-source scoring health statistics.

        Only includes sources with at least min_sample scored jobs.
        Results ordered by qualifying_rate ascending (worst first).

        Each row includes:
          source, scored_count, avg_score, pct_below_threshold,
          qualifying_count, qualifying_rate (0–100),
          global_qualifying_rate (same value on every row for easy comparison).
        """
        rows = self._conn.execute(
            """
            WITH totals AS (
                SELECT
                    COUNT(*)                                                    AS total_scored,
                    SUM(CASE WHEN score >= ? AND status = 'active' THEN 1 ELSE 0 END) AS total_qualifying
                FROM jobs
                WHERE scored_at IS NOT NULL AND score IS NOT NULL
            )
            SELECT
                source,
                COUNT(*)                                                        AS scored_count,
                ROUND(AVG(score), 3)                                            AS avg_score,
                ROUND(100.0 * SUM(CASE WHEN score < ? THEN 1 ELSE 0 END)
                      / COUNT(*), 1)                                            AS pct_below_threshold,
                SUM(CASE WHEN score >= ? AND status = 'active' THEN 1 ELSE 0 END) AS qualifying_count,
                ROUND(100.0 * SUM(CASE WHEN score >= ? AND status = 'active' THEN 1 ELSE 0 END)
                      / COUNT(*), 2)                                            AS qualifying_rate,
                ROUND(100.0 * (SELECT total_qualifying FROM totals)
                      / MAX((SELECT total_scored FROM totals), 1), 2)          AS global_qualifying_rate
            FROM jobs
            WHERE scored_at IS NOT NULL AND score IS NOT NULL
            GROUP BY source
            HAVING COUNT(*) >= ?
            ORDER BY qualifying_rate ASC
            """,
            (min_match_score, min_match_score, min_match_score, min_match_score, min_sample),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_stale_jobs(
        self,
        candidate_hash: str,
        ttl_days: int,
        force: bool = False,
    ) -> list[sqlite3.Row]:
        """Return non-disqualified jobs that need re-scoring.

        A job is stale when any of:
          - scored_at IS NULL (never scored)
          - scored_at < now - ttl_days (enrichment data may have changed)
          - score_candidate_hash != candidate_hash (profile/weights changed)

        If force=True, returns all non-disqualified jobs (same as get_jobs_for_scoring).
        """
        if force:
            return self.get_jobs_for_scoring()
        return self._conn.execute(
            """
            SELECT j.*, c.glassdoor_rating, c.glassdoor_review_count, c.layoff_flag,
                   c.layoff_date, c.layoff_size, c.headcount_trend, c.funding_stage,
                   c.last_funding_date, c.eng_salary_p50, c.blacklisted, c.blacklist_reason,
                   c.previously_applied, c.previous_application_outcome, c.data_sources,
                   c.risk_signals,
                   c.id AS company_obj_id,
                   c.name AS company_obj_name,
                   c.domain AS company_obj_domain
            FROM jobs j LEFT JOIN companies c ON j.company_id = c.id
            WHERE j.status != 'disqualified'
              AND (
                    j.scored_at IS NULL
                 OR j.scored_at < datetime('now', ?)
                 OR j.score_candidate_hash != ?
              )
            ORDER BY j.discovered_at DESC
            """,
            (f"-{ttl_days} days", candidate_hash),
        ).fetchall()

    # ------------------------------------------------------------------
    # Phase 4: Application state machine
    # ------------------------------------------------------------------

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

    # ------------------------------------------------------------------
    # Phase 4: Blocked questions
    # ------------------------------------------------------------------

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
                     required, options_json, suggested_answer)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    application_id,
                    job_id,
                    q["question_label"],
                    q["field_type"],
                    int(q.get("required", True)),
                    q.get("options_json"),
                    q.get("suggested_answer"),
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

    # ------------------------------------------------------------------
    # Phase 4: Candidate profile
    # ------------------------------------------------------------------

    def load_candidate_profile(self) -> dict | None:
        """Return the stored candidate profile as a dict, or None if not set."""
        row = self._conn.execute(
            "SELECT data_json FROM candidate_profile WHERE id = 1"
        ).fetchone()
        if row is None:
            return None
        return json.loads(row["data_json"])

    def save_candidate_profile(self, data: dict) -> None:
        """Upsert the single candidate profile row."""
        now = _now()
        self._conn.execute(
            """
            INSERT INTO candidate_profile (id, data_json, updated_at)
            VALUES (1, ?, ?)
            ON CONFLICT(id) DO UPDATE SET data_json = excluded.data_json,
                                          updated_at = excluded.updated_at
            """,
            (json.dumps(data), now),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Phase 3b: Portfolio items
    # ------------------------------------------------------------------

    def get_portfolio_items(self) -> list[sqlite3.Row]:
        """Return all portfolio items ordered by display_order, then id."""
        return self._conn.execute(
            "SELECT * FROM portfolio_items ORDER BY display_order ASC, id ASC"
        ).fetchall()

    def upsert_portfolio_item(self, item: dict) -> int:
        """Insert or update a portfolio item. Returns the row id."""
        now = _now()
        data = dict(item)
        # JSON-encode list fields
        for field in ("tech_stack",):
            val = data.get(field)
            if val is not None and not isinstance(val, str):
                data[field] = json.dumps(val)

        if "id" in data and data["id"] is not None:
            item_id = data.pop("id")
            sets = ", ".join(f"{k} = ?" for k in data)
            self._conn.execute(
                f"UPDATE portfolio_items SET {sets}, updated_at = ? WHERE id = ?",
                list(data.values()) + [now, item_id],
            )
            self._conn.commit()
            return item_id
        else:
            data.pop("id", None)
            cols = list(data.keys())
            placeholders = ", ".join("?" for _ in cols)
            cur = self._conn.execute(
                f"INSERT INTO portfolio_items ({', '.join(cols)}) VALUES ({placeholders})",
                list(data.values()),
            )
            self._conn.commit()
            return cur.lastrowid

    def delete_portfolio_item(self, item_id: int) -> None:
        """Delete a portfolio item by id."""
        self._conn.execute("DELETE FROM portfolio_items WHERE id = ?", (item_id,))
        self._conn.commit()

    def reorder_portfolio_items(self, ordered_ids: list[int]) -> None:
        """Set display_order for each id based on its position in ordered_ids."""
        for pos, item_id in enumerate(ordered_ids):
            self._conn.execute(
                "UPDATE portfolio_items SET display_order = ? WHERE id = ?",
                (pos, item_id),
            )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Phase 3b: Settings
    # ------------------------------------------------------------------

    def get_settings(self) -> dict:
        """Return all settings as {key: parsed_value}."""
        rows = self._conn.execute("SELECT key, value FROM settings").fetchall()
        result = {}
        for row in rows:
            if not row["value"]:
                continue
            try:
                result[row["key"]] = json.loads(row["value"])
            except json.JSONDecodeError:
                pass  # corrupt row — skip rather than crash the whole pipeline
        return result

    def get_setting(self, key: str, default=None):
        """Return a single setting value (JSON-decoded), or *default* if not found."""
        row = self._conn.execute(
            "SELECT value FROM settings WHERE key = ?", (key,)
        ).fetchone()
        if not row or not row["value"]:
            return default
        try:
            return json.loads(row["value"])
        except json.JSONDecodeError:
            return default

    def set_setting(self, key: str, value) -> None:
        """Upsert a single setting. value is JSON-encoded before storage."""
        now = _now()
        self._conn.execute(
            "INSERT OR REPLACE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
            (key, json.dumps(value), now),
        )
        self._conn.commit()

    def seed_settings_from_config(self, config: "AppConfig") -> None:
        """Seed dashboard-tunable settings to DB using INSERT OR IGNORE.

        Only seeds the keys that the dashboard Settings UI can read and write:
        scoring weights, limits, and source toggles. Everything else (board
        operational params, LLM, browser, enrichment, etc.) lives in config.yaml
        and is never stored in the DB.

        Existing user-changed values are never overwritten.
        """
        now = _now()
        seeds: list[tuple[str, str]] = []

        def _add(key: str, value) -> None:
            seeds.append((key, json.dumps(value)))

        # Scoring
        _add("scoring.company_job_blend",    config.scoring.company_job_blend)
        _add("scoring.weights.stability",    config.scoring.weights.stability)
        _add("scoring.weights.culture",      config.scoring.weights.culture)
        _add("scoring.weights.compensation", config.scoring.weights.compensation)
        _add("scoring.weights.funding",      config.scoring.weights.funding)
        _add("scoring.weights.salary",       config.scoring.weights.salary)
        _add("scoring.weights.recency",      config.scoring.weights.recency)
        _add("scoring.weights.remote",           config.scoring.weights.remote)
        _add("scoring.weights.interview_weight", config.scoring.weights.interview_weight)
        _add("scoring.weights.role_fit",         config.scoring.weights.role_fit)
        _add("scoring.weights.rate_vs_market",       config.scoring.weights.rate_vs_market)
        _add("scoring.weights.contract_length_score", config.scoring.weights.contract_length_score)
        _add("scoring.weights.extension_likelihood",  config.scoring.weights.extension_likelihood)
        _add("scoring.weights.ir35_penalty",          config.scoring.weights.ir35_penalty)
        _add("scoring.weights.client_type",           config.scoring.weights.client_type)
        _add("scoring.weights.interview_weight",      config.scoring.weights.interview_weight)

        # Limits
        _add("limits.max_applications_per_day",    config.limits.max_applications_per_day)
        _add("limits.min_match_score",             config.limits.min_match_score)
        _add("limits.max_per_company",             config.limits.max_per_company)
        _add("limits.submission_delay_min_seconds", config.limits.submission_delay_min_seconds)
        _add("limits.submission_delay_max_seconds", config.limits.submission_delay_max_seconds)
        _add("limits.auto_submit_enabled",          config.limits.auto_submit_enabled)

        # Source toggles
        _add("discovery.sources.remotive",            config.discovery.sources.remotive)
        _add("discovery.sources.hn_who_is_hiring",    config.discovery.sources.hn_who_is_hiring)
        _add("discovery.sources.greenhouse",          config.discovery.sources.greenhouse)
        _add("discovery.sources.lever",               config.discovery.sources.lever)
        _add("discovery.sources.mock_board",          config.discovery.sources.mock_board)
        _add("discovery.sources.smartrecruiters",     config.discovery.sources.smartrecruiters)
        _add("discovery.sources.careerjunction",      config.discovery.sources.careerjunction)
        _add("discovery.sources.pnet",                config.discovery.sources.pnet)
        _add("discovery.sources.executive_placements", config.discovery.sources.executive_placements)
        _add("discovery.sources.emerge",              config.discovery.sources.emerge)
        _add("discovery.sources.hire_resolve",        config.discovery.sources.hire_resolve)
        _add("discovery.sources.jobspresso",          config.discovery.sources.jobspresso)
        _add("discovery.sources.peopleperhour",       config.discovery.sources.peopleperhour)
        _add("discovery.sources.freelancer",          config.discovery.sources.freelancer)
        _add("discovery.sources.twine",               config.discovery.sources.twine)
        _add("discovery.sources.truelancer",          config.discovery.sources.truelancer)
        _add("discovery.sources.upwork",              config.discovery.sources.upwork)
        _add("discovery.sources.jobicy",              config.discovery.sources.jobicy)
        _add("discovery.sources.working_nomads",      config.discovery.sources.working_nomads)
        _add("discovery.sources.arc_dev",             config.discovery.sources.arc_dev)
        _add("discovery.sources.indeed",              config.discovery.sources.indeed)
        _add("discovery.sources.mozilla",             config.discovery.sources.mozilla)
        _add("discovery.sources.anthropic_jobs",      config.discovery.sources.anthropic_jobs)
        _add("discovery.sources.hitmarker",           config.discovery.sources.hitmarker)

        # Email alert adapter toggles + classifier settings
        _add("email.alert_adapters.careerjunction_alert",    config.email.alert_adapters_careerjunction_alert)
        _add("email.alert_adapters.executiveplacements_alert", config.email.alert_adapters_executiveplacements_alert)
        _add("email.alert_adapters.fiverr_alert",            config.email.alert_adapters_fiverr_alert)
        _add("email.alert_adapters.twine_alert",             config.email.alert_adapters_twine_alert)
        _add("email.alert_adapters.generic_alert",           config.email.alert_adapters_generic_alert)
        _add("email.classifier.confidence_threshold",        config.email.classifier_confidence_threshold)
        _add("email.classifier.llm_fallback",                config.email.classifier_llm_fallback)

        # GitHub monitor
        _add("github_monitor.enabled",                       config.github_monitor.enabled)
        _add("github_monitor.seed_enabled",                  config.github_monitor.seed_enabled)

        # GitLab monitor
        _add("gitlab_monitor.enabled",                       config.gitlab_monitor.enabled)
        _add("gitlab_monitor.seed_enabled",                  config.gitlab_monitor.seed_enabled)

        # Proactive outreach
        _add("outreach.enabled",                             config.outreach.enabled)

        # Source health auto-suppression
        _add("scoring.source_auto_disable",                  config.scoring.source_auto_disable)

        self._conn.executemany(
            "INSERT OR IGNORE INTO settings (key, value, updated_at) VALUES (?, ?, ?)",
            [(k, v, now) for k, v in seeds],
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # LLM usage tracking
    # ------------------------------------------------------------------

    def record_llm_usage(self, model: str, input_tokens: int, output_tokens: int, calls: int) -> None:
        """Upsert today's token usage for the given model (accumulated, not reset)."""
        today = datetime.now(timezone.utc).date().isoformat()
        self._conn.execute(
            """
            INSERT INTO llm_usage_log (date, model, input_tokens, output_tokens, call_count, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(date, model) DO UPDATE SET
                input_tokens  = input_tokens  + excluded.input_tokens,
                output_tokens = output_tokens + excluded.output_tokens,
                call_count    = call_count    + excluded.call_count,
                updated_at    = excluded.updated_at
            """,
            (today, model, input_tokens, output_tokens, calls, _now()),
        )
        self._conn.commit()

    def get_llm_cost_summary(self) -> dict:
        """Return token usage aggregated as today / this month / all-time + last 30 days."""
        # Model-aware pricing ($ per token). Fallback to historical Claude Haiku rates
        # so existing rows in llm_usage_log still display a cost estimate.
        _MODEL_PRICES: dict[str, tuple[float, float]] = {
            "llama-3.3-70b-versatile": (0.59 / 1_000_000, 0.79 / 1_000_000),
        }
        _DEFAULT_IN  = 0.80 / 1_000_000  # Claude Haiku (historical rows)
        _DEFAULT_OUT = 4.00 / 1_000_000

        today = datetime.now(timezone.utc).date().isoformat()
        month = today[:7]  # "YYYY-MM"

        try:
            rows = self._conn.execute(
                "SELECT date, model, input_tokens, output_tokens, call_count "
                "FROM llm_usage_log ORDER BY date DESC"
            ).fetchall()
        except Exception:
            rows = []

        def _cost(i: int, o: int, model: str = "") -> float:
            in_price, out_price = _MODEL_PRICES.get(model, (_DEFAULT_IN, _DEFAULT_OUT))
            return round(i * in_price + o * out_price, 4)

        def _agg(subset) -> dict:
            i = sum(r["input_tokens"]  for r in subset)
            o = sum(r["output_tokens"] for r in subset)
            c = sum(r["call_count"]    for r in subset)
            cost = sum(_cost(r["input_tokens"], r["output_tokens"], r["model"] or "") for r in subset)
            return {"input_tokens": i, "output_tokens": o, "calls": c, "cost_usd": round(cost, 4)}

        return {
            "today":      _agg([r for r in rows if r["date"] == today]),
            "this_month": _agg([r for r in rows if r["date"].startswith(month)]),
            "all_time":   _agg(rows),
            "daily": [
                {
                    "date":     r["date"],
                    "calls":    r["call_count"],
                    "cost_usd": _cost(r["input_tokens"], r["output_tokens"], r["model"] or ""),
                }
                for r in rows[:30]
            ],
        }

    # ------------------------------------------------------------------
    # Phase 4a.1: Structured resume
    # ------------------------------------------------------------------

    def load_resume_structured(self) -> dict | None:
        """Return the stored structured resume as a dict, or None if not extracted."""
        row = self._conn.execute(
            "SELECT resume_structured_json FROM candidate_profile WHERE id = 1"
        ).fetchone()
        if row is None or not row["resume_structured_json"]:
            return None
        return json.loads(row["resume_structured_json"])

    def save_resume_structured(self, data: dict) -> None:
        """Persist the structured resume JSON. Profile row must already exist."""
        self._conn.execute(
            "UPDATE candidate_profile SET resume_structured_json = ?, updated_at = ? WHERE id = 1",
            (json.dumps(data), _now()),
        )
        self._conn.commit()

    # ------------------------------------------------------------------
    # Phase 4e: Application submission audit
    # ------------------------------------------------------------------

    def save_application_audit(
        self,
        application_id: int,
        filled_form: "FilledForm",
        tailored_cv: dict | None,
    ) -> None:
        """Persist submitted form answers (with resolution metadata) and tailored CV JSON."""
        from envoy.ats.schemas import FilledForm  # noqa: F401 — TYPE_CHECKING guard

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

    # ------------------------------------------------------------------
    # Phase 6: Orchestrator queries
    # ------------------------------------------------------------------

    # Recruiter sources where "company" is the agency name, not the actual client.
    # These are exempt from the per-company cap and best-per-company dedup.
    _RECRUITER_SOURCES = (
        "hire_resolve", "executive_placements", "emerge",
        "hire_resolve_alert", "executiveplacements_alert",
    )

    def get_applicable_jobs(self, limit: int) -> list[sqlite3.Row]:
        """Return jobs eligible for application, ordered by score DESC.

        Eligibility criteria:
        - score >= limits.min_match_score (from settings, default 0.6)
        - status != 'disqualified'
        - source is currently enabled in discovery.sources.* settings
        - no existing application row in any state for this job_id
        - per-company cap: max limits.max_per_company submitted/awaiting applications
          per company name in the last 30 days (0 = no cap; recruiter sources exempt)
        - best-per-company: for direct employers, only the highest-scoring unapplied
          job per company is eligible (next-best becomes eligible once top is applied)
        """
        score_row = self._conn.execute(
            "SELECT value FROM settings WHERE key = 'limits.min_match_score'"
        ).fetchone()
        min_score: float = json.loads(score_row["value"]) if score_row else 0.6

        cap_row = self._conn.execute(
            "SELECT value FROM settings WHERE key = 'limits.max_per_company'"
        ).fetchone()
        max_per_company: int = json.loads(cap_row["value"]) if cap_row else 1

        # Build list of disabled discovery sources from settings.
        # Exclude sub-keys (e.g. discovery.sources.careerjunction.min_score) so they are
        # never mistakenly treated as source-enable toggles.
        disabled_rows = self._conn.execute(
            "SELECT key, value FROM settings "
            "WHERE key LIKE 'discovery.sources.%' "
            "AND key NOT LIKE 'discovery.sources.%.%'"
        ).fetchall()
        disabled_sources = [
            row["key"].removeprefix("discovery.sources.")
            for row in disabled_rows
            if json.loads(row["value"]) is False
        ]

        # Build per-source min_score overrides for the score filter.
        override_rows = self._conn.execute(
            "SELECT key, value FROM settings "
            "WHERE key LIKE 'discovery.sources.%.min_score'"
        ).fetchall()
        source_min_scores: dict[str, float] = {}
        for row in override_rows:
            parts = row["key"].split(".")
            if len(parts) == 4:
                v = json.loads(row["value"])
                if v is not None:
                    source_min_scores[parts[2]] = float(v)

        if source_min_scores:
            case_parts = " ".join("WHEN ? THEN ?" for _ in source_min_scores)
            score_clause = f"j.score >= (CASE j.source {case_parts} ELSE ? END)"
            score_params: list = [x for pair in source_min_scores.items() for x in pair] + [min_score]
        else:
            score_clause = "j.score >= ?"
            score_params = [min_score]

        rp = ",".join("?" * len(self._RECRUITER_SOURCES))  # recruiter placeholders
        disabled_clause = ""
        disabled_params: list = []
        if disabled_sources:
            dp = ",".join("?" * len(disabled_sources))
            disabled_clause = f"AND j.source NOT IN ({dp})"
            disabled_params = disabled_sources

        return self._conn.execute(
            f"""
            SELECT j.*
            FROM jobs j
            WHERE {score_clause}
              AND j.status != 'disqualified'
              AND j.canonical_job_id IS NULL
              {disabled_clause}
              AND NOT EXISTS (
                  SELECT 1 FROM applications a WHERE a.job_id = j.id
              )
              AND (
                  ? = 0
                  OR j.source IN ({rp})
                  OR j.company IS NULL
                  OR (
                      SELECT COUNT(*) FROM applications a2
                      JOIN jobs j2 ON a2.job_id = j2.id
                      WHERE j2.company = j.company
                        AND a2.state IN ('submitted', 'awaiting_approval')
                        AND a2.last_updated >= datetime('now', '-30 days')
                  ) < ?
              )
              AND (
                  j.source IN ({rp})
                  OR j.company IS NULL
                  OR NOT EXISTS (
                      SELECT 1 FROM jobs j3
                      WHERE j3.company = j.company
                        AND j3.score > j.score
                        AND j3.status != 'disqualified'
                        AND j3.canonical_job_id IS NULL
                        AND NOT EXISTS (SELECT 1 FROM applications a3 WHERE a3.job_id = j3.id)
                        AND j3.source NOT IN ({rp})
                  )
              )
            ORDER BY
              CASE WHEN j.source IN ('freelancer','truelancer','peopleperhour','twine','upwork')
                   THEN 0 ELSE 1 END ASC,
              COUNT(*) OVER (PARTITION BY j.source) DESC,
              j.score DESC,
              j.discovered_at DESC
            LIMIT ?
            """,
            (
                *score_params,
                *disabled_params,
                max_per_company, *self._RECRUITER_SOURCES, max_per_company,  # per-company cap clause
                *self._RECRUITER_SOURCES, *self._RECRUITER_SOURCES,           # best-per-company clause
                limit,
            ),
        ).fetchall()

    def get_submitted_today(self) -> int:
        """Return count of applications submitted today (UTC)."""
        row = self._conn.execute(
            """
            SELECT COUNT(*) AS n
            FROM applications
            WHERE state = 'submitted'
              AND DATE(last_updated) = DATE('now')
            """
        ).fetchone()
        return row["n"] if row else 0

    def get_recent_company_application_counts(
        self, recruiter_sources: tuple[str, ...], window_days: int = 30
    ) -> dict[str, int]:
        """Return {company: count} for submitted/awaiting_approval applications in the
        last *window_days* days.  Used to seed the in-memory per-company cap counter
        in the orchestrator so the cap is enforced within a single cycle even when
        multiple jobs for the same company are fetched at once.

        Recruiter sources (where 'company' is the agency, not the client) are excluded
        from the returned dict so they are never capped.
        """
        rp = ",".join("?" * len(recruiter_sources))
        rows = self._conn.execute(
            f"""
            SELECT j.company, COUNT(*) AS n
            FROM applications a
            JOIN jobs j ON a.job_id = j.id
            WHERE a.state IN ('submitted', 'awaiting_approval')
              AND a.last_updated >= datetime('now', '-{window_days} days')
              AND j.company IS NOT NULL
              AND j.source NOT IN ({rp})
            GROUP BY j.company
            """,
            recruiter_sources,
        ).fetchall()
        return {row["company"]: row["n"] for row in rows}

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
        """Return all awaiting_approval applications joined with job details."""
        return self._conn.execute(
            """
            SELECT a.id, a.job_id, a.cover_letter, a.submitted_form_json, a.tailored_cv_json,
                   j.apply_url, j.source, j.ats_type, j.title, j.company
            FROM applications a
            JOIN jobs j ON a.job_id = j.id
            WHERE a.state = 'awaiting_approval'
            ORDER BY a.id
            """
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

    # ------------------------------------------------------------------
    # Phase 5a: Email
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

    def get_application_by_thread_id(self, thread_id: str) -> "sqlite3.Row | None":
        """Return an application linked to this Gmail thread_id, or None."""
        return self._conn.execute(
            "SELECT * FROM applications WHERE gmail_thread_id = ?", (thread_id,)
        ).fetchone()

    def get_all_applications(self) -> "list[sqlite3.Row]":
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

    def get_email_log(
        self,
        *,
        application_id: int | None = None,
        category: str | None = None,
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
        if category is not None:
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
        actioned: bool | None = None,
    ) -> int:
        """Return total count matching the given filters."""
        conditions: list[str] = []
        params: list = []

        if application_id is not None:
            conditions.append("application_id = ?")
            params.append(application_id)
        if category is not None:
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

    # ------------------------------------------------------------------
    # Orchestrator run status
    # ------------------------------------------------------------------

    def mark_interrupted_runs(self) -> int:
        """Mark any 'running' orchestrator_runs rows as 'interrupted'.

        Called at dashboard startup. Background tasks die with the uvicorn
        process, so any 'running' row left over from a previous process is
        guaranteed stale. For standalone daemon runs, the daemon will
        overwrite the row with 'completed'/'failed' when it finishes.

        Returns the number of rows updated.
        """
        try:
            cur = self._conn.execute(
                "UPDATE orchestrator_runs SET status='interrupted', completed_at=datetime('now') "
                "WHERE status='running'"
            )
            self._conn.commit()
            return cur.rowcount
        except Exception:
            return 0

    def get_orchestrator_status(self) -> dict:
        """Return current and recent orchestrator run info for the pipeline view."""
        def _parse(row) -> dict | None:
            if row is None:
                return None
            d = dict(row)
            for field in ("summary_json", "stage_timings_json", "errors_json", "steps_json"):
                raw = d.pop(field, None)
                key = field.replace("_json", "")
                if raw:
                    try:
                        d[key] = json.loads(raw)
                    except Exception:
                        d[key] = None
                else:
                    d[key] = None
            return d

        current = self._conn.execute(
            "SELECT * FROM orchestrator_runs WHERE status='running' "
            "ORDER BY started_at DESC LIMIT 1"
        ).fetchone()

        last_done = self._conn.execute(
            "SELECT * FROM orchestrator_runs WHERE status IN ('completed','failed') "
            "ORDER BY completed_at DESC LIMIT 1"
        ).fetchone()

        recent = self._conn.execute(
            "SELECT id, started_at, completed_at, status, errors_json, summary_json, stage_timings_json "
            "FROM orchestrator_runs ORDER BY started_at DESC LIMIT 20"
        ).fetchall()

        parsed_current = _parse(current)

        # Live stats: count jobs actually written to DB since this run started
        live_stats: dict | None = None
        if parsed_current:
            run_start = parsed_current.get("started_at")
            if run_start:
                row = self._conn.execute(
                    "SELECT COUNT(*) AS cnt FROM jobs WHERE discovered_at >= ?",
                    (run_start,),
                ).fetchone()
                if row:
                    live_stats = {
                        "discovered": row["cnt"],
                        "new": row["cnt"],
                    }

        return {
            "is_running": current is not None,
            "current": parsed_current,
            "last_completed": _parse(last_done),
            "recent_runs": [_parse(dict(r)) for r in recent],
            "live_stats": live_stats,
        }

    # ── Review queue ──────────────────────────────────────────────────────────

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
        from datetime import datetime, timezone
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
        if type:
            return self._conn.execute(
                "SELECT * FROM review_queue WHERE status = 'pending' AND type = ?"
                " ORDER BY created_at ASC",
                (type,),
            ).fetchall()
        return self._conn.execute(
            "SELECT * FROM review_queue WHERE status = 'pending'"
            " AND type != 'outreach_contact'"
            " ORDER BY created_at ASC"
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
        from datetime import datetime, timezone
        self._conn.execute(
            "UPDATE review_queue SET status = ?, resolved_at = ?, resolution_notes = ? WHERE id = ?",
            (status, datetime.now(timezone.utc).isoformat(), notes, review_id),
        )
        self._conn.commit()

    # ── Outreach log ──────────────────────────────────────────────────────────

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
        from datetime import datetime, timezone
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
    ) -> None:
        self._conn.execute(
            """UPDATE outreach_log
               SET status = ?,
                   review_queue_id = COALESCE(?, review_queue_id),
                   sent_at = COALESCE(?, sent_at)
               WHERE id = ?""",
            (status, review_queue_id, sent_at, outreach_id),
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

    def get_companies_with_board_token(self, ats_type: str) -> list[dict]:
        """Return [{name, board_token}] for all companies with a stored board token.

        Board tokens are written by update_company_board_token() when any adapter
        surfaces a job whose apply_url is classified as Greenhouse or Lever.
        """
        key = f"{ats_type}_slug"
        rows = self._conn.execute(
            "SELECT name, raw_json FROM companies WHERE raw_json IS NOT NULL"
        ).fetchall()
        result: list[dict] = []
        for row in rows:
            try:
                raw = json.loads(row["raw_json"])
                token = raw.get(key)
                if token:
                    result.append({"name": row["name"], "board_token": token})
            except (ValueError, TypeError):
                pass
        return result

    # ------------------------------------------------------------------
    # Freelance platform bid budgets
    # ------------------------------------------------------------------

    def get_bid_budget(self, platform: str) -> dict | None:
        """Return the current bid budget for a freelance platform.

        Auto-resets the period if ``period_start + period_days <= today`` so
        the orchestrator always sees a fresh count at the start of a new cycle.

        Returns None if the platform has no budget row (not bid-limited or
        migration not yet applied).
        """
        import datetime as _dt

        row = self._conn.execute(
            "SELECT * FROM platform_bid_budgets WHERE platform = ?",
            (platform,),
        ).fetchone()
        if row is None:
            return None

        row = dict(row)
        period_start = _dt.date.fromisoformat(row["period_start"])
        today = _dt.date.today()
        if (today - period_start).days >= row["period_days"]:
            # Period has rolled over — refill the budget.
            new_remaining = row["proposals_per_period"]
            new_start = today.isoformat()
            self._conn.execute(
                "UPDATE platform_bid_budgets "
                "SET proposals_remaining = ?, period_start = ?, updated_at = ? "
                "WHERE platform = ?",
                (new_remaining, new_start, _now(), platform),
            )
            self._conn.commit()
            row["proposals_remaining"] = new_remaining
            row["period_start"] = new_start

        return row

    def decrement_bid(self, platform: str) -> None:
        """Subtract one proposal from the remaining count for a platform.

        The count floors at 0 — never goes negative.
        """
        self._conn.execute(
            "UPDATE platform_bid_budgets "
            "SET proposals_remaining = MAX(0, proposals_remaining - 1), "
            "updated_at = ? "
            "WHERE platform = ?",
            (_now(), platform),
        )
        self._conn.commit()

    def set_bid_budget(
        self,
        platform: str,
        *,
        proposals_remaining: int | None = None,
        proposals_per_period: int | None = None,
        period_days: int | None = None,
        reset_period: bool = False,
    ) -> None:
        """Upsert a platform's bid budget. Called from the settings API.

        Only the supplied keyword arguments are updated; others are left
        unchanged. ``reset_period=True`` sets ``period_start`` to today so the
        countdown restarts.
        """
        import datetime as _dt

        existing = self._conn.execute(
            "SELECT * FROM platform_bid_budgets WHERE platform = ?",
            (platform,),
        ).fetchone()

        today = _dt.date.today().isoformat()
        now = _now()

        if existing is None:
            from envoy.database.migration import _PLATFORM_BID_DEFAULTS
            defaults = _PLATFORM_BID_DEFAULTS.get(platform, {"proposals_per_period": 5, "period_days": 30})
            self._conn.execute(
                "INSERT INTO platform_bid_budgets "
                "(platform, proposals_remaining, proposals_per_period, period_days, period_start, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (
                    platform,
                    proposals_remaining if proposals_remaining is not None else defaults["proposals_per_period"],
                    proposals_per_period if proposals_per_period is not None else defaults["proposals_per_period"],
                    period_days if period_days is not None else defaults["period_days"],
                    today,
                    now,
                ),
            )
        else:
            row = dict(existing)
            new_remaining = proposals_remaining if proposals_remaining is not None else row["proposals_remaining"]
            new_per_period = proposals_per_period if proposals_per_period is not None else row["proposals_per_period"]
            new_days = period_days if period_days is not None else row["period_days"]
            new_start = today if reset_period else row["period_start"]
            self._conn.execute(
                "UPDATE platform_bid_budgets "
                "SET proposals_remaining = ?, proposals_per_period = ?, "
                "period_days = ?, period_start = ?, updated_at = ? "
                "WHERE platform = ?",
                (new_remaining, new_per_period, new_days, new_start, now, platform),
            )

        self._conn.commit()

    def get_all_bid_budgets(self) -> list[dict]:
        """Return all platform bid budget rows ordered by platform name."""
        rows = self._conn.execute(
            "SELECT * FROM platform_bid_budgets ORDER BY platform"
        ).fetchall()
        return [dict(r) for r in rows]

    # ── LLM task queue (credits exhaustion) ───────────────────────────────────

    def enqueue_llm_task(
        self,
        task_type: str,
        job_id: int | None = None,
        application_id: int | None = None,
        error_message: str | None = None,
    ) -> int:
        """Record an LLM task that could not be completed due to credits exhaustion.

        task_type examples: 'llm_fit', 'cv_tailoring', 'cover_letter',
        'answer_generation', 'web_signals', 'outreach_draft'.

        Returns the new row id.
        """
        now = _now()
        cur = self._conn.execute(
            """
            INSERT OR IGNORE INTO llm_task_queue
                (task_type, job_id, application_id, status, error_message, created_at)
            VALUES (?, ?, ?, 'pending', ?, ?)
            """,
            (task_type, job_id, application_id, error_message, now),
        )
        self._conn.commit()
        return cur.lastrowid

    def get_llm_queue(self, status: str = "pending") -> list[dict]:
        """Return queued LLM tasks, joined with job title/company for display."""
        rows = self._conn.execute(
            """
            SELECT q.*,
                   j.title       AS job_title,
                   j.company     AS job_company,
                   j.source      AS job_source
            FROM llm_task_queue q
            LEFT JOIN jobs j ON q.job_id = j.id
            WHERE q.status = ?
            ORDER BY q.created_at DESC
            LIMIT 200
            """,
            (status,),
        ).fetchall()
        return [dict(r) for r in rows]

    def get_llm_queue_count(self) -> int:
        """Return count of pending LLM queue items."""
        row = self._conn.execute(
            "SELECT COUNT(*) AS n FROM llm_task_queue WHERE status = 'pending'"
        ).fetchone()
        return row["n"] if row else 0

    def mark_llm_task_completed(self, task_id: int) -> None:
        """Mark a single queue item as completed."""
        self._conn.execute(
            "UPDATE llm_task_queue SET status = 'completed', processed_at = ? WHERE id = ?",
            (_now(), task_id),
        )
        self._conn.commit()

    def clear_llm_queue(self) -> int:
        """Delete all pending queue items. Returns count deleted."""
        cur = self._conn.execute(
            "DELETE FROM llm_task_queue WHERE status = 'pending'"
        )
        self._conn.commit()
        return cur.rowcount
