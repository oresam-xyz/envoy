from __future__ import annotations
import json
import sqlite3
from typing import TYPE_CHECKING

from envoy.database._utils import _now


class _JobsMixin:
    if TYPE_CHECKING:
        _conn: sqlite3.Connection

    _EMAIL_ALERT_BUMP = 0.05

    # Recruiter sources where "company" is the agency name, not the actual client.
    # These are exempt from the per-company cap and best-per-company dedup.
    _RECRUITER_SOURCES = (
        "hire_resolve", "executive_placements", "emerge",
        "hire_resolve_alert", "executiveplacements_alert",
    )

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
        salary_min_converted: int | None = None,
        salary_max_converted: int | None = None,
        salary_converted_currency: str | None = None,
        via_inbound_email: bool = False,
        inbound_sender: str | None = None,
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
                 role_type, day_rate, contract_length, inside_ir35, salary_period,
                 salary_min_converted, salary_max_converted, salary_converted_currency,
                 via_inbound_email, inbound_sender)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (source, external_id) DO UPDATE SET
                title                    = excluded.title,
                company                  = excluded.company,
                location                 = excluded.location,
                remote                   = excluded.remote,
                url                      = excluded.url,
                apply_url                = excluded.apply_url,
                ats_type                 = excluded.ats_type,
                salary_min               = excluded.salary_min,
                salary_max               = excluded.salary_max,
                salary_currency          = excluded.salary_currency,
                description              = excluded.description,
                raw_json                 = excluded.raw_json,
                score                    = COALESCE(excluded.score, jobs.score),
                posted_at                = excluded.posted_at,
                role_type                = excluded.role_type,
                day_rate                 = excluded.day_rate,
                contract_length          = excluded.contract_length,
                inside_ir35              = excluded.inside_ir35,
                salary_period            = excluded.salary_period,
                salary_min_converted     = COALESCE(excluded.salary_min_converted, jobs.salary_min_converted),
                salary_max_converted     = COALESCE(excluded.salary_max_converted, jobs.salary_max_converted),
                salary_converted_currency = COALESCE(excluded.salary_converted_currency, jobs.salary_converted_currency),
                via_inbound_email        = excluded.via_inbound_email,
                inbound_sender           = excluded.inbound_sender
            """,
            (source, external_id, title, company, location, int(remote), url, apply_url,
             ats_type, salary_min, salary_max, salary_currency,
             description, raw, now, score, posted_at,
             role_type, day_rate, contract_length, _inside_ir35, salary_period,
             salary_min_converted, salary_max_converted, salary_converted_currency,
             int(via_inbound_email), inbound_sender),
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

    def update_job_domain(self, job_id: int, domain: str | None) -> None:
        """Persist LLM-classified domain label on an existing job row."""
        self._conn.execute(
            "UPDATE jobs SET domain=? WHERE id=?",
            (domain, job_id),
        )
        self._conn.commit()

    def update_job_salary_converted(
        self,
        job_id: int,
        salary_min_converted: int | None,
        salary_max_converted: int | None,
        salary_converted_currency: str | None,
    ) -> None:
        """Persist candidate-currency converted salary on an existing job row."""
        self._conn.execute(
            "UPDATE jobs SET salary_min_converted=?, salary_max_converted=?, "
            "salary_converted_currency=? WHERE id=?",
            (salary_min_converted, salary_max_converted, salary_converted_currency, job_id),
        )
        self._conn.commit()

    def get_jobs_with_salary(self) -> list[sqlite3.Row]:
        """Return all jobs that have a salary currency and at least one salary value."""
        return self._conn.execute(
            """
            SELECT id, salary_min, salary_max, salary_currency, salary_period
            FROM jobs
            WHERE salary_currency IS NOT NULL
              AND (salary_min IS NOT NULL OR salary_max IS NOT NULL)
            """
        ).fetchall()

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

    def get_job_by_dedup_hash(self, dedup_hash: str) -> sqlite3.Row | None:
        """Return the job row matching dedup_hash, or None."""
        return self._conn.execute(
            "SELECT * FROM jobs WHERE dedup_hash = ?", (dedup_hash,)
        ).fetchone()

    def get_canonical_job_by_source_title(
        self,
        source: str,
        title_lower: str,
        window_days: int = 30,
    ) -> sqlite3.Row | None:
        """Return the most recently discovered canonical job matching source + title (case-insensitive).

        Used for intra-source title deduplication: catches re-posted listings where
        the apply URL (and therefore the dedup hash) differs but the job is the same.
        Only considers jobs discovered within window_days to allow genuine re-posts
        of the same role after an extended gap.

        title_lower must already be lowercased and stripped by the caller.
        """
        return self._conn.execute(
            """
            SELECT id, source, title, discovered_at
              FROM jobs
             WHERE source = ?
               AND LOWER(title) = ?
               AND canonical_job_id IS NULL
               AND discovered_at >= datetime('now', ?)
             ORDER BY discovered_at DESC
             LIMIT 1
            """,
            (source, title_lower, f"-{window_days} days"),
        ).fetchone()

    def get_job_by_company_title(self, company: str, title: str) -> sqlite3.Row | None:
        """Return an existing canonical job matching company + title (case-insensitive).

        Used by the inbound email path to detect duplicates against jobs that may
        not have a dedup_hash (e.g. manually-entered jobs). Prefers non-disqualified
        rows; returns the most recently discovered match.
        """
        return self._conn.execute(
            """
            SELECT id, source, title, company, discovered_at
              FROM jobs
             WHERE LOWER(TRIM(company)) = LOWER(TRIM(?))
               AND LOWER(TRIM(title))   = LOWER(TRIM(?))
               AND canonical_job_id IS NULL
             ORDER BY disqualified ASC, discovered_at DESC
             LIMIT 1
            """,
            (company, title),
        ).fetchone()

    def get_external_ids_by_source(self, source: str) -> set[str]:
        """Return the set of all external_ids stored for a given source adapter."""
        rows = self._conn.execute(
            "SELECT external_id FROM jobs WHERE source = ?", (source,)
        ).fetchall()
        return {r["external_id"] for r in rows}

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

    def get_source_health(self, min_match_score: float) -> list[dict]:
        """Return per-source scoring health statistics.

        Only includes sources with at least 50 total jobs (scored or not).
        Results ordered by qualifying_rate ascending (worst first).

        Each row includes:
          source, total_count, scored_count, coverage_pct, avg_score,
          pct_below_threshold, qualifying_count, qualifying_rate (0–100),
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
                COUNT(*)                                                        AS total_count,
                COUNT(CASE WHEN score IS NOT NULL THEN 1 END)                  AS scored_count,
                ROUND(100.0 * COUNT(CASE WHEN score IS NOT NULL THEN 1 END)
                      / COUNT(*), 1)                                            AS coverage_pct,
                ROUND(AVG(score), 3)                                            AS avg_score,
                ROUND(100.0 * SUM(CASE WHEN score IS NOT NULL AND score < ? THEN 1 ELSE 0 END)
                      / MAX(COUNT(CASE WHEN score IS NOT NULL THEN 1 END), 1), 1) AS pct_below_threshold,
                SUM(CASE WHEN score >= ? AND status = 'active' THEN 1 ELSE 0 END) AS qualifying_count,
                ROUND(100.0 * SUM(CASE WHEN score >= ? AND status = 'active' THEN 1 ELSE 0 END)
                      / MAX(COUNT(CASE WHEN score IS NOT NULL THEN 1 END), 1), 2) AS qualifying_rate,
                ROUND(100.0 * (SELECT total_qualifying FROM totals)
                      / MAX((SELECT total_scored FROM totals), 1), 2)          AS global_qualifying_rate
            FROM jobs
            GROUP BY source
            HAVING COUNT(*) >= 50
            ORDER BY qualifying_rate ASC
            """,
            (min_match_score, min_match_score, min_match_score, min_match_score),
        ).fetchall()
        return [dict(r) for r in rows]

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
                  OR j.company IS NULL OR j.company = ''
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
                  OR j.company IS NULL OR j.company = ''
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

    def get_hn_job_raw(self, company_id: int) -> dict:
        """Return raw_json dict from the most recent HN job for this company, with description as 'text'."""
        row = self._conn.execute(
            """
            SELECT raw_json, description FROM jobs
            WHERE source = 'hn_who_is_hiring' AND company_id = ?
            ORDER BY discovered_at DESC LIMIT 1
            """,
            (company_id,),
        ).fetchone()
        if not row:
            return {}
        result = json.loads(row["raw_json"]) if row["raw_json"] else {}
        if not result.get("text") and row["description"]:
            result["text"] = row["description"]
        return result
