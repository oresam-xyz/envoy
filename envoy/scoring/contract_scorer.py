"""
Contract role scoring engine — Phase 2.2b.2 (LLM-primary redesign).

Hard disqualifiers (blacklist, IR35 preference, rate floor, location) are
checked here. All preference-level scoring is delegated to the LLM in
llm_fit.py. Returns a placeholder 0.5 score that run.py replaces with the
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

logger = logging.getLogger("envoy.scoring.contract_scorer")


class ContractScorer:
    """Check hard disqualifiers for a contract (job, company, candidate) triple.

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
                "Unhandled error scoring contract job=%s company=%s",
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

        # IR35 disqualifier — only fires when candidate is explicitly outside-only
        if job.inside_ir35 is True:
            pref = getattr(candidate, "ir35_preference", None)
            if pref == "outside_only":
                return "inside_ir35"

        # Location mismatch
        if (
            not job.remote
            and candidate.remote_ok
            and job.location is not None
            and candidate.locations
        ):
            loc_lower = job.location.lower().strip()
            _UNKNOWN_LOCATIONS = {"undisclosed", "n/a", "na", "unknown", "tbc", "tbd", "various"}
            _SALARY_LOC_RE = re.compile(
                r"r\s*[\d,.]|per\s+(?:hour|month|annum|day)\b", re.IGNORECASE
            )
            if (
                not _SALARY_LOC_RE.search(loc_lower)
                and loc_lower not in _UNKNOWN_LOCATIONS
                and not self._location_compat.get(job.location, True)
            ):
                return "location_mismatch"

        # Rate hard floor (80% threshold)
        day_rate = job.day_rate
        preferred = getattr(candidate, "preferred_day_rate", None) or 0
        if day_rate is not None and preferred > 0:
            floor_jc = self._floor_in_currency(
                job.currency,
                float(preferred),
                getattr(candidate, "day_rate_currency", None),
            )
            if day_rate < floor_jc * 0.8:
                return "rate_below_floor"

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
