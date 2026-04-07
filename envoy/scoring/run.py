"""
Rescore all jobs in the database — Phase 2.2b.

Usage:
    python -m envoy.scoring.run
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from datetime import date, datetime, timezone
from pathlib import Path

from envoy.config import AppConfig, load_config
from envoy.database.migration import apply_migration
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.schemas import Company, HeadcountTrend, Job
from envoy.candidate.profile import CandidateProfile, load_profile
from envoy.scoring.scorer import JobScorer
from envoy.scoring.schemas import SignalResult
from envoy.scoring.location import candidate_locations_hash, resolve_location_compat
from envoy.scoring.llm_fit import compute_llm_fit, candidate_fit_hash

logger = logging.getLogger("envoy.scoring.run")

# Fields that Job.__init__ accepts (extra="forbid" means we must whitelist)
_JOB_FIELDS = {
    "external_id", "source", "title", "company_name", "company_domain",
    "location", "remote", "salary_min", "salary_max", "currency",
    "description", "apply_url", "url", "tags", "posted_at", "discovered_at", "raw",
    # Contract classification fields — Phase 2.3f
    "role_type", "day_rate", "contract_length", "inside_ir35",
    "salary_period",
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


def rescore_all(config: AppConfig, db: DatabaseTracker, limit: int | None = None) -> dict:
    """Re-score every non-disqualified job that has a company record.

    Args:
        limit: Process at most this many jobs. None = unlimited.

    Returns ``{"rescored": n, "disqualified": n}``.
    """
    from envoy.candidate.salary import compute_and_store_floor_conversions, refresh_due

    profile = load_profile(db) or CandidateProfile(
        first_name="", last_name="", email="",
    )

    # Lazy weekly refresh — only when stored conversions are stale or missing
    if refresh_due(db):
        compute_and_store_floor_conversions(profile, db)

    if not (profile.skills or profile.roles):
        logger.warning(
            "Candidate profile has no skills or roles configured — "
            "LLM fit scoring is disabled until the profile is updated. "
            "Go to the dashboard Profile view to add your skills."
        )

    stored = db.get_salary_floor_conversions()
    floor_cache = {k: v[0] for k, v in stored.items()}

    scorer = JobScorer(config.scoring, floor_cache=floor_cache)
    rows = db.get_jobs_for_scoring()
    if limit is not None:
        rows = rows[:limit]

    # --- LLM location pre-resolution ---
    # Collect unique on-site job locations that fail the substring check, then ask the
    # LLM (once, batched) whether they are within commuting distance of the candidate's
    # locations. Results are cached in SQLite; the LLM is only called for new strings.
    scoring_profile = profile
    if profile.locations:
        c_hash = candidate_locations_hash(profile.locations)
        _UNKNOWN_LOCS = {"undisclosed", "n/a", "na", "unknown", "tbc", "tbd", "various"}
        _SALARY_LOC_RE = re.compile(
            r"r\s*[\d,.]|per\s+(?:hour|month|annum|day)\b", re.IGNORECASE
        )
        unmatched = {
            row["location"]
            for row in rows
            if row["location"]
            and row["location"].lower().strip() not in _UNKNOWN_LOCS
            and not _SALARY_LOC_RE.search(row["location"])
            and not any(loc.lower() in row["location"].lower() for loc in profile.locations)
        }
        if unmatched:
            cached_compat: dict[str, bool] = {}
            to_resolve: list[str] = []
            for loc in unmatched:
                result = db.get_location_compat(loc, c_hash)
                if result is None:
                    to_resolve.append(loc)
                else:
                    cached_compat[loc] = result

            if to_resolve:
                try:
                    from envoy.llm.client import LLMClient
                    llm = LLMClient(config.llm.base_url, config.llm.model)
                    resolved = resolve_location_compat(to_resolve, profile.locations, llm)
                    db.save_location_compat([(loc, c_hash, v) for loc, v in resolved.items()])
                    cached_compat.update(resolved)
                except Exception:
                    logger.warning(
                        "Location LLM resolution failed — treating %d unresolved location(s) as compatible",
                        len(to_resolve),
                    )
                    for loc in to_resolve:
                        cached_compat[loc] = True

            extra_locs = [loc for loc, ok in cached_compat.items() if ok]
            if extra_locs:
                scoring_profile = profile.model_copy(
                    update={"locations": profile.locations + extra_locs}
                )
                logger.info(
                    "Location compat: %d extra location(s) accepted via LLM/cache",
                    len(extra_locs),
                )

    # --- LLM fit pre-computation ---
    # Build a map of job_id → (adjustment, reasoning) for all rows, drawing from the
    # SQLite cache where possible and calling the LLM only for cache misses.
    llm_fit_map: dict[int, tuple[float, str]] = {}
    c_fit_hash = candidate_fit_hash(scoring_profile)

    for row in rows:
        cached_fit = db.get_llm_score_cache(row["id"], c_fit_hash)
        if cached_fit is not None:
            llm_fit_map[row["id"]] = cached_fit

    uncached_rows = [r for r in rows if r["id"] not in llm_fit_map]
    if uncached_rows:
        try:
            from envoy.llm.client import LLMClient
            llm_client = LLMClient(config.llm.base_url, config.llm.model)
            to_persist: list[tuple[int, str, float, str]] = []
            for row in uncached_rows:
                try:
                    job_obj = _row_to_job(row)
                    company_obj = _row_to_company(row)
                    adj, reason = compute_llm_fit(job_obj, company_obj, scoring_profile, llm_client)
                    llm_fit_map[row["id"]] = (adj, reason)
                    to_persist.append((row["id"], c_fit_hash, adj, reason))
                except Exception:
                    logger.warning("LLM fit skipped for job id=%d", row["id"])
            if to_persist:
                db.save_llm_score_cache(to_persist)
            logger.info(
                "LLM fit: %d computed, %d from cache",
                len(to_persist),
                len(rows) - len(uncached_rows),
            )
        except Exception:
            logger.warning("LLM fit pre-computation failed — scoring without LLM adjustment")

    # --- LLM role type classification ---
    # For jobs still marked 'unknown' after deterministic handler-time classification,
    # ask the LLM to resolve them before scoring so ContractScorer can be routed correctly.
    # Results are written back to the DB and patched in-memory via role_type_overrides.
    role_type_overrides: dict[int, str] = {}
    unknown_rows = [r for r in rows if (r["role_type"] or "unknown") == "unknown"]
    if unknown_rows:
        try:
            from envoy.llm.client import LLMClient
            from envoy.scoring.contract_classifier import classify_role_type_llm
            llm_rt = LLMClient(config.llm.base_url, config.llm.model)
            for row in unknown_rows:
                try:
                    rt_result = classify_role_type_llm(
                        row["title"] or "", row["description"] or "", llm_rt
                    )
                    rt = rt_result["role_type"]
                    db.update_job_role_type(
                        row["id"],
                        rt,
                        day_rate=rt_result.get("day_rate"),
                        contract_length=rt_result.get("contract_length"),
                        inside_ir35=rt_result.get("inside_ir35"),
                    )
                    role_type_overrides[row["id"]] = rt
                except Exception:
                    logger.warning("LLM role type classification failed for job id=%d", row["id"])
            logger.info(
                "LLM role type: classified %d unknown job(s)",
                len(role_type_overrides),
            )
        except Exception:
            logger.warning("LLM role type pre-computation failed — scoring unknowns as permanent")

    rescored = disqualified = 0
    for row in rows:
        try:
            job = _row_to_job(row)
            company = _row_to_company(row)

            # Apply LLM role type override — sqlite3.Row is read-only so patch via model_copy
            effective_role_type = role_type_overrides.get(row["id"], job.role_type)
            if effective_role_type != job.role_type:
                job = job.model_copy(update={"role_type": effective_role_type})

            if job.role_type in ("contract", "contract_to_hire"):
                from envoy.scoring.contract_scorer import ContractScorer
                result = ContractScorer(config.scoring).score(job, company, scoring_profile)
            else:
                result = scorer.score(job, company, scoring_profile)

            # Apply LLM fit adjustment (bounded ±0.10, additive on top of deterministic score)
            adj, reason = llm_fit_map.get(row["id"], (0.0, "not computed"))
            if adj != 0.0 and result.status != "disqualified":
                result.signals.append(SignalResult(
                    name="llm_fit",
                    value=adj,
                    weight=0.0,     # applied directly, not via weighted_average
                    contributed=True,
                    note=reason,
                ))
                result.final_score = max(0.0, min(1.0, result.final_score + adj))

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


def main() -> None:
    import argparse
    parser = argparse.ArgumentParser(description="Re-score all jobs in the database")
    parser.add_argument(
        "--limit", type=int, default=None, metavar="N",
        help="Score at most N jobs (default: unlimited)",
    )
    parser.add_argument(
        "--config", default="config.yaml",
        help="Path to config.yaml (default: config.yaml)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    db_path = Path.home() / ".envoy" / "tracker.db"
    cfg = load_config(args.config)
    apply_migration(db_path)
    with DatabaseTracker(db_path) as tracker:
        result = rescore_all(cfg, tracker, limit=args.limit)
    print(f"Rescored: {result['rescored']}, Disqualified: {result['disqualified']}")


if __name__ == "__main__":
    main()
