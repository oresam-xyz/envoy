"""
Hard disqualifier checks — extracted from JobScorer / ContractScorer.

check_disqualifiers() is the single entry point. It runs before any LLM call
so we don't waste tokens on jobs that are definitively unsuitable.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.candidate.profile import CandidateProfile
    from envoy.discovery.schemas import Company, Job

# Matches salary/rate data that sometimes appears in the location field
_SALARY_LOC_RE = re.compile(
    r"r\s*[\d,.]|per\s+(?:hour|month|annum|day)\b",
    re.IGNORECASE,
)

_UNKNOWN_LOCATIONS = {"undisclosed", "n/a", "na", "unknown", "tbc", "tbd", "various"}


def check_disqualifiers(
    job: "Job",
    company: "Company",
    candidate: "CandidateProfile",
    floor_cache: dict,
    location_compat: dict[str, bool] | None = None,
) -> tuple[bool, str | None]:
    """Return (is_disqualified, reason) for a job/company/candidate triple.

    Checks are ordered cheapest-first. Returns on the first match so we never
    do more work than needed.

    Args:
        floor_cache: pre-converted salary floors keyed by currency code (upper).
                     Built by compute_and_store_floor_conversions().
        location_compat: optional LLM-resolved {job_location: compatible} map.
                         If None, location check is skipped for fuzzy cases.
    """
    # 1. Company blacklisted
    if company.blacklisted:
        reason = company.blacklist_reason or "no reason given"
        return True, f"company_blacklisted: {reason}"

    # 2. Previously applied with bad outcome
    if company.previously_applied and company.previous_application_outcome in (
        "rejected", "ghosted"
    ):
        return True, f"previously_applied: {company.previous_application_outcome}"

    # 3. Salary below floor (permanent/recurring roles only — skip one-off project budgets)
    if (
        job.salary_max is not None
        and (candidate.salary_floor or 0) > 0
        and job.salary_period != "fixed"
    ):
        from envoy.scoring.salary_period import to_annual
        floor = _floor_in_currency(
            job.currency, candidate.salary_floor, candidate.salary_currency, floor_cache
        )
        if to_annual(job.salary_max, job.salary_period) < floor:
            return True, "salary_below_floor"

    # 4. Location mismatch (on-site job, candidate has location preferences)
    if not job.remote and candidate.remote_ok and job.location and candidate.locations:
        loc_lower = job.location.lower().strip()
        if (
            not _SALARY_LOC_RE.search(loc_lower)
            and loc_lower not in _UNKNOWN_LOCATIONS
        ):
            if location_compat is not None:
                if not location_compat.get(job.location, True):
                    return True, "location_mismatch"
            # If no compat map provided, skip — LLM scoring will penalise appropriately

    # 5. IR35 mismatch (contract roles)
    if job.inside_ir35 is True:
        pref = getattr(candidate, "ir35_preference", None)
        if pref == "outside_only":
            return True, "inside_ir35"

    # 6. Day rate below floor (contract roles, 80% threshold)
    if job.day_rate is not None:
        preferred = getattr(candidate, "preferred_day_rate", None) or 0
        if preferred > 0:
            floor_rate = _floor_in_currency(
                job.currency,
                float(preferred),
                getattr(candidate, "day_rate_currency", None),
                floor_cache,
            )
            if job.day_rate < floor_rate * 0.8:
                return True, "rate_below_floor"

    return False, None


def _floor_in_currency(
    job_currency: str | None,
    raw_floor: float,
    candidate_currency: str | None,
    floor_cache: dict,
) -> float:
    """Return the candidate's salary floor converted to the job's currency.

    Uses pre-computed floor_cache where possible; falls back to raw_floor
    when conversion data is unavailable.
    """
    if job_currency:
        cached = floor_cache.get(job_currency.upper())
        if cached is not None:
            return cached
    if not job_currency or not candidate_currency:
        return raw_floor
    if job_currency.upper() == candidate_currency.upper():
        return raw_floor
    return raw_floor  # conversion unavailable — conservative fallback
