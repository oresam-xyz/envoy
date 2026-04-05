"""
Rescore all jobs in the database — Phase 2.2b.

Usage:
    python -m job_agent.scoring.run
"""

from __future__ import annotations

import json
import logging
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from job_agent.config import AppConfig, load_config
from job_agent.database.migration import apply_migration
from job_agent.database.tracker import DatabaseTracker
from job_agent.discovery.schemas import Company, HeadcountTrend, Job
from job_agent.candidate.profile import CandidateProfile, load_profile
from job_agent.scoring.scorer import JobScorer

logger = logging.getLogger("job_agent.scoring.run")

# Fields that Job.__init__ accepts (extra="forbid" means we must whitelist)
_JOB_FIELDS = {
    "external_id", "source", "title", "company_name", "company_domain",
    "location", "remote", "salary_min", "salary_max", "currency",
    "description", "apply_url", "url", "tags", "posted_at", "discovered_at", "raw",
}

# Fields from the companies table that map to Company model fields
_COMPANY_ALIAS = {
    "company_obj_id":     "id",
    "company_obj_name":   "name",
    "company_obj_domain": "domain",
}

_COMPANY_FIELDS = {
    "id", "name", "domain", "aliases", "industry", "size_band", "headquarters",
    "founded_year", "description", "glassdoor_rating", "glassdoor_ceo_approval",
    "glassdoor_review_count", "blind_rating", "blind_sentiment_summary",
    "interview_difficulty", "interview_experience", "funding_stage", "total_raised",
    "last_funding_date", "investors", "valuation_estimate", "layoff_flag",
    "layoff_date", "layoff_size", "headcount_trend", "eng_salary_p25",
    "eng_salary_p50", "eng_salary_p75", "equity_typical", "bonus_typical",
    "recruiter_name", "recruiter_email", "recruiter_linkedin", "company_match_score",
    "blacklisted", "blacklist_reason", "previously_applied",
    "previous_application_outcome", "notes", "last_refreshed", "data_sources", "raw_json",
}


def _parse_date(value: str | None) -> date | None:
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except (ValueError, TypeError):
        return None


def _parse_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except (ValueError, TypeError):
        return None


def _parse_json_list(value: str | None) -> list:
    if not value:
        return []
    try:
        result = json.loads(value)
        return result if isinstance(result, list) else []
    except (json.JSONDecodeError, TypeError):
        return []


def _row_to_job(row: sqlite3.Row) -> Job:
    d: dict = {}
    keys = row.keys()

    # Map DB column "company" → Job field "company_name"
    if "company" in keys and row["company"] is not None:
        d["company_name"] = row["company"]

    # Map DB column "salary_currency" → Job field "currency"
    if "salary_currency" in keys and row["salary_currency"] is not None:
        d["currency"] = row["salary_currency"]

    for field in _JOB_FIELDS:
        if field in d:
            continue  # already set via alias
        if field not in keys:
            continue
        val = row[field]
        if field == "remote":
            d[field] = bool(val) if val is not None else False
        elif field in ("posted_at", "discovered_at"):
            parsed = _parse_datetime(val)
            if parsed is not None:
                d[field] = parsed
        elif field == "tags":
            d[field] = _parse_json_list(val)
        elif field == "raw":
            if isinstance(val, str):
                try:
                    d[field] = json.loads(val)
                except (json.JSONDecodeError, TypeError):
                    d[field] = {}
            elif isinstance(val, dict):
                d[field] = val
        else:
            if val is not None:
                d[field] = val

    # Ensure required fields have defaults
    d.setdefault("company_name", "unknown")
    d.setdefault("description", "")
    d.setdefault("apply_url", "")
    d.setdefault("url", "")
    return Job(**d)


def _row_to_company(row: sqlite3.Row) -> Company:
    d: dict = {}
    keys = row.keys()

    # Handle aliased company columns
    for alias, real in _COMPANY_ALIAS.items():
        if alias in keys and row[alias] is not None:
            d[real] = row[alias]

    for field in _COMPANY_FIELDS:
        if field in d:
            continue  # already set via alias
        if field not in keys:
            continue
        val = row[field]
        if field in ("layoff_flag", "blacklisted", "previously_applied"):
            d[field] = bool(val) if val is not None else False
        elif field in ("layoff_date", "last_funding_date"):
            parsed = _parse_date(val)
            if parsed is not None:
                d[field] = parsed
        elif field == "last_refreshed":
            parsed = _parse_datetime(val)
            if parsed is not None:
                d[field] = parsed
        elif field in ("aliases", "investors", "data_sources"):
            d[field] = _parse_json_list(val)
        elif field == "raw_json":
            if isinstance(val, str):
                try:
                    d[field] = json.loads(val)
                except (json.JSONDecodeError, TypeError):
                    d[field] = {}
            elif isinstance(val, dict):
                d[field] = val
        elif field == "headcount_trend":
            if val:
                try:
                    d[field] = HeadcountTrend(val)
                except ValueError:
                    d[field] = HeadcountTrend.UNKNOWN
        else:
            if val is not None:
                d[field] = val

    return Company(**d)


def rescore_all(config: AppConfig, db: DatabaseTracker) -> dict:
    """Re-score every non-disqualified job that has a company record.

    Returns ``{"rescored": n, "disqualified": n}``.
    """
    from job_agent.candidate.salary import compute_and_store_floor_conversions, refresh_due

    profile = load_profile(db) or CandidateProfile(
        first_name="", last_name="", email="",
        remote_ok=config.candidate.remote_ok,
        locations=list(config.candidate.locations),
    )

    # Lazy weekly refresh — only when stored conversions are stale or missing
    if refresh_due(db):
        compute_and_store_floor_conversions(profile, db)

    stored = db.get_salary_floor_conversions()
    floor_cache = {k: v[0] for k, v in stored.items()}

    scorer = JobScorer(config.scoring, floor_cache=floor_cache)
    rows = db.get_jobs_for_scoring()
    rescored = disqualified = 0
    for row in rows:
        try:
            job = _row_to_job(row)
            company = _row_to_company(row)
            result = scorer.score(job, company, profile)
            db.update_job_score(
                row["id"],
                result.final_score,
                result.breakdown_as_dict(),
                result.status,
                result.disqualify_reason,
            )
            if result.status == "disqualified":
                disqualified += 1
            else:
                rescored += 1
                if company.id is not None:
                    db.update_company_match_score(company.id, result.final_score)
        except Exception:
            logger.exception("rescore_all: failed for job id=%d", row["id"])
    return {"rescored": rescored, "disqualified": disqualified}


if __name__ == "__main__":
    import sys

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    config_path = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("config.yaml")
    db_path = Path.home() / ".job-agent" / "tracker.db"

    cfg = load_config(config_path)
    apply_migration(db_path)
    with DatabaseTracker(db_path) as tracker:
        result = rescore_all(cfg, tracker)
    print(f"Rescored: {result['rescored']}, Disqualified: {result['disqualified']}")
