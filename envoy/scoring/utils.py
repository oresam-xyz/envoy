"""Shared utilities for converting SQLite rows to Job/Company model objects.

Used by the orchestrator's _rescore_stale() and any future callers that query
get_jobs_for_scoring() / get_stale_jobs().
"""

from __future__ import annotations

import json
import sqlite3
from datetime import date, datetime, timezone

from envoy.discovery.schemas import Company, HeadcountTrend, Job

# Fields that Job.__init__ accepts
_JOB_FIELDS = {
    "external_id", "source", "title", "company_name", "company_domain",
    "location", "remote", "salary_min", "salary_max", "currency",
    "description", "apply_url", "url", "tags", "posted_at", "discovered_at", "raw",
    "role_type", "day_rate", "contract_length", "inside_ir35",
    "salary_period",
}

# Aliased columns from the JOIN query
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
    "risk_signals",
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


def row_to_job(row: sqlite3.Row) -> Job:
    """Convert a joined DB row (from get_jobs_for_scoring / get_stale_jobs) to a Job."""
    d: dict = {}
    keys = row.keys()

    if "company" in keys and row["company"] is not None:
        d["company_name"] = row["company"]
    if "salary_currency" in keys and row["salary_currency"] is not None:
        d["currency"] = row["salary_currency"]

    for field in _JOB_FIELDS:
        if field in d:
            continue
        if field not in keys:
            continue
        val = row[field]
        if field == "remote":
            d[field] = bool(val) if val is not None else False
        elif field == "inside_ir35":
            d[field] = bool(val) if val is not None else None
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

    d.setdefault("company_name", "unknown")
    d.setdefault("description", "")
    d.setdefault("apply_url", "")
    d.setdefault("url", "")
    return Job(**d)


def row_to_company(row: sqlite3.Row) -> Company:
    """Convert a joined DB row to a Company."""
    d: dict = {}
    keys = row.keys()

    for alias, real in _COMPANY_ALIAS.items():
        if alias in keys and row[alias] is not None:
            d[real] = row[alias]

    for field in _COMPANY_FIELDS:
        if field in d:
            continue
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
                    parsed = json.loads(val)
                    # Guard against double-encoded values (parse produces a string,
                    # not a dict) — leave unset so the model default {} applies.
                    if isinstance(parsed, dict):
                        d[field] = parsed
                except (json.JSONDecodeError, TypeError):
                    d[field] = {}
            elif isinstance(val, dict):
                d[field] = val
        elif field == "risk_signals":
            if isinstance(val, str):
                try:
                    parsed = json.loads(val)
                    d[field] = parsed if isinstance(parsed, list) else None
                except (json.JSONDecodeError, TypeError):
                    d[field] = None
            elif isinstance(val, list):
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

    # Jobs with no matched company record (company_id IS NULL) produce all-NULL
    # company columns from the LEFT JOIN — name is required on Company so we
    # fall back to "unknown" rather than raising a ValidationError.
    d.setdefault("name", "unknown")
    return Company(**d)
