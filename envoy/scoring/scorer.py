"""
Job scoring engine — Phase 2.2b (LLM-primary redesign).

Hard disqualifiers (blacklist, salary floor, location) are checked here.
All preference-level scoring is delegated to the LLM in llm_fit.py.
This class returns a placeholder 0.5 score that run.py replaces with the
LLM score after the disqualifier check.
"""

from __future__ import annotations

import logging
import re

from typing import TYPE_CHECKING

from envoy.config import ScoringConfig
from envoy.discovery.schemas import Company, Job
from envoy.candidate.profile import CandidateProfile
from envoy.scoring.schemas import ScoringResult

if TYPE_CHECKING:
    from envoy.utils.currency import CurrencyConverter

logger = logging.getLogger("envoy.scoring.scorer")

# Matches salary/rate data that sometimes ends up in the location field
_SALARY_LOC_RE = re.compile(
    r"r\s*[\d,.]|per\s+(?:hour|month|annum|day)\b",
    re.IGNORECASE,
)


class JobScorer:
    """Check hard disqualifiers for a (job, company, candidate) triple.

    Returns ScoringResult(0.5, 0.5, 0.5) for non-disqualified jobs — the LLM
    in run.py replaces this placeholder with the actual fit score.
    """

    def __init__(
        self,
        config: ScoringConfig,
        converter: "CurrencyConverter | None" = None,
        floor_cache: dict[str, float] | None = None,
        location_compat: dict[str, bool] | None = None,
    ) -> None:
        self._config = config
        self._converter = converter
        self._floor_cache: dict[str, float] = floor_cache or {}
        self._location_compat: dict[str, bool] = location_compat or {}

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def score(
        self,
        job: Job,
        company: Company,
        candidate: CandidateProfile,
    ) -> ScoringResult:
        """Entry point. Never raises — exceptions return score=0.5."""
        try:
            return self._score(job, company, candidate)
        except Exception:
            logger.exception(
                "Unhandled error scoring job=%s company=%s",
                job.external_id,
                company.name,
            )
            return ScoringResult(company_score=0.5, job_score=0.5, final_score=0.5)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _score(
        self,
        job: Job,
        company: Company,
        candidate: CandidateProfile,
    ) -> ScoringResult:
        disqualify_reason = self._check_disqualifiers(job, company, candidate)
        if disqualify_reason:
            return ScoringResult(
                company_score=0.0,
                job_score=0.0,
                final_score=0.0,
                status="disqualified",
                disqualify_reason=disqualify_reason,
            )
        # Placeholder — run.py will replace this with the LLM score
        return ScoringResult(company_score=0.5, job_score=0.5, final_score=0.5)

    # ------------------------------------------------------------------
    # Hard disqualifiers
    # ------------------------------------------------------------------

    def _check_disqualifiers(
        self,
        job: Job,
        company: Company,
        candidate: CandidateProfile,
    ) -> str | None:
        if company.blacklisted:
            reason = company.blacklist_reason or "no reason given"
            return f"company_blacklisted: {reason}"

        if company.previously_applied and company.previous_application_outcome in (
            "rejected", "ghosted"
        ):
            outcome = company.previous_application_outcome
            return f"previously_applied: {outcome}"

        if (
            job.salary_max is not None
            and (candidate.salary_floor or 0) > 0
        ):
            from envoy.scoring.salary_period import to_annual
            floor_in_job_currency = self._floor_in_currency(
                job.currency, candidate.salary_floor, candidate.salary_currency
            )
            salary_max_annual = to_annual(job.salary_max, job.salary_period)
            if salary_max_annual < floor_in_job_currency:
                return "salary_below_floor"

        if (
            not job.remote
            and candidate.remote_ok
            and job.location is not None
            and candidate.locations
        ):
            loc_lower = job.location.lower().strip()
            _UNKNOWN_LOCATIONS = {"undisclosed", "n/a", "na", "unknown", "tbc", "tbd", "various"}
            if _SALARY_LOC_RE.search(loc_lower):
                pass  # salary/rate data in location field — treat as unknown
            elif loc_lower not in _UNKNOWN_LOCATIONS:
                if not self._location_compat.get(job.location, True):
                    return "location_mismatch"

        return None

    # ------------------------------------------------------------------
    # Currency helpers
    # ------------------------------------------------------------------

    def _floor_in_currency(
        self,
        job_currency: str | None,
        raw_floor: float,
        candidate_currency: str | None,
    ) -> float:
        if job_currency:
            cached = self._floor_cache.get(job_currency.upper())
            if cached is not None:
                return cached
        if not job_currency or not candidate_currency:
            return raw_floor
        if job_currency.upper() == candidate_currency.upper():
            return raw_floor
        if self._converter is None:
            return raw_floor
        return self._converter.convert(raw_floor, candidate_currency, job_currency)

    def _to_candidate_currency(
        self,
        amount: float,
        from_currency: str | None,
        to_currency: str | None,
    ) -> float:
        if not from_currency or not to_currency:
            return amount
        if from_currency.upper() == to_currency.upper():
            return amount
        if self._converter is None:
            return amount
        return self._converter.convert(amount, from_currency, to_currency)
