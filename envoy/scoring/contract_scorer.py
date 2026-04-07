"""
Contract role scoring engine — Phase 2.2b.2.

Parallel to JobScorer but designed for contract/freelance engagements.
Company signals are largely irrelevant for short-term work — ContractScorer
focuses on: rate vs. candidate preference, engagement length, extension
likelihood, IR35 status, and client type.

No LLM calls. Same interface as JobScorer: score(job, company, candidate) -> ScoringResult.
"""

from __future__ import annotations

import logging
import re

from typing import TYPE_CHECKING

from envoy.config import ScoringConfig
from envoy.discovery.schemas import Company, Job
from envoy.candidate.profile import CandidateProfile
from envoy.scoring.schemas import ScoringResult, SignalResult

if TYPE_CHECKING:
    from envoy.utils.currency import CurrencyConverter

logger = logging.getLogger("envoy.scoring.contract_scorer")

# Extension / ongoing engagement signals
_EXTENSION_POSITIVE = re.compile(
    r"\b("
    r"ongoing"
    r"|view\s+to\s+extend"
    r"|extension\s+possible"
    r"|rolling\s+contract"
    r"|long[\s\-]term"
    r"|potential\s+to\s+extend"
    r"|open[\s\-]ended"
    r"|initially\s+\d+\s+months?\s+with"
    r")\b",
    re.IGNORECASE,
)

# Direct client signals (preferred)
_DIRECT_CLIENT = re.compile(
    r"\b("
    r"direct\s+client"
    r"|end[\s\-]client"
    r"|no\s+agency"
    r"|no\s+intermediary"
    r"|direct\s+engagement"
    r")\b",
    re.IGNORECASE,
)

# Agency-to-client signals (less preferred)
_AGENCY_TO_CLIENT = re.compile(
    r"\b("
    r"through\s+(?:our\s+)?client"
    r"|on\s+behalf\s+of\s+(?:our\s+)?client"
    r"|placed\s+with"
    r")\b",
    re.IGNORECASE,
)

_MONTHS_RE = re.compile(r"(\d+)\s*(month|week|year)s?\b", re.IGNORECASE)


class ContractScorer:
    """Score a contract (job, company, candidate) triple deterministically.

    Returns a ScoringResult with company_score=0.0 (not applicable for
    short-term engagements) and final_score == job_score.
    """

    def __init__(
        self,
        config: ScoringConfig,
        converter: "CurrencyConverter | None" = None,
        floor_cache: dict[str, float] | None = None,
    ) -> None:
        self._config = config
        self._converter = converter
        self._floor_cache: dict[str, float] = floor_cache or {}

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
            return ScoringResult(company_score=0.0, job_score=0.5, final_score=0.5)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _score(
        self,
        job: Job,
        company: Company,
        candidate: CandidateProfile,
    ) -> ScoringResult:
        w = self._config.weights

        # 1. Hard disqualifiers
        disqualify_reason = self._check_disqualifiers(job, company, candidate)
        if disqualify_reason:
            return ScoringResult(
                company_score=0.0,
                job_score=0.0,
                final_score=0.0,
                status="disqualified",
                disqualify_reason=disqualify_reason,
            )

        # 2. Contract signals (job-centric — no company/job blend)
        signals = [
            self._rate_signal(job, candidate, w.rate_vs_market),
            self._contract_length_signal(job, w.contract_length_score),
            self._extension_signal(job, w.extension_likelihood),
            self._ir35_signal(job, candidate, w.ir35_penalty),
            self._client_type_signal(job, w.client_type),
            # Minimal company stability — low weight (company longevity matters less)
            self._stability_signal(company, w.stability * 0.3),
        ]

        final_score = self._weighted_average(signals)

        return ScoringResult(
            company_score=0.0,    # not meaningful for contract roles
            job_score=final_score,
            final_score=final_score,
            signals=signals,
        )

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

        # Rate hard floor (80% threshold — a little below preferred to avoid over-filtering)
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
    # Signals
    # ------------------------------------------------------------------

    def _rate_signal(
        self, job: Job, candidate: CandidateProfile, weight: float
    ) -> SignalResult:
        preferred = getattr(candidate, "preferred_day_rate", None) or 0
        if job.day_rate is None:
            return SignalResult(
                name="rate_vs_market",
                value=None,
                weight=weight,
                contributed=False,
                note="day rate not advertised",
            )
        if preferred == 0:
            return SignalResult(
                name="rate_vs_market",
                value=None,
                weight=weight,
                contributed=False,
                note="preferred_day_rate not configured",
            )

        floor_jc = self._floor_in_currency(
            job.currency,
            float(preferred),
            getattr(candidate, "day_rate_currency", None),
        )

        if job.day_rate >= floor_jc * 1.2:
            value, note = 1.0, f"rate={job.day_rate} ≥ floor×1.2 ({floor_jc:.0f})"
        elif job.day_rate >= floor_jc:
            value, note = 0.7, f"rate={job.day_rate} at floor ({floor_jc:.0f})"
        elif job.day_rate >= floor_jc * 0.9:
            value, note = 0.4, f"rate={job.day_rate} slightly below floor ({floor_jc:.0f})"
        else:
            value, note = 0.1, f"rate={job.day_rate} well below floor ({floor_jc:.0f})"

        return SignalResult(
            name="rate_vs_market",
            value=value,
            weight=weight,
            contributed=True,
            note=note,
        )

    def _contract_length_signal(self, job: Job, weight: float) -> SignalResult:
        if job.contract_length is None:
            return SignalResult(
                name="contract_length",
                value=None,
                weight=weight,
                contributed=False,
                note="contract length not specified",
            )
        months = self._parse_months(job.contract_length)
        if months is None:
            return SignalResult(
                name="contract_length",
                value=None,
                weight=weight,
                contributed=False,
                note=f"could not parse length: {job.contract_length!r}",
            )
        if months >= 12:
            value = 1.0
        elif months >= 6:
            value = 0.75
        elif months >= 3:
            value = 0.5
        else:
            value = 0.25
        return SignalResult(
            name="contract_length",
            value=value,
            weight=weight,
            contributed=True,
            note=f"{months} months",
        )

    def _extension_signal(self, job: Job, weight: float) -> SignalResult:
        if _EXTENSION_POSITIVE.search(job.description or ""):
            return SignalResult(
                name="extension_likelihood",
                value=0.9,
                weight=weight,
                contributed=True,
                note="extension keywords detected",
            )
        return SignalResult(
            name="extension_likelihood",
            value=None,
            weight=weight,
            contributed=False,
            note="no extension signals",
        )

    def _ir35_signal(
        self, job: Job, candidate: CandidateProfile, weight: float
    ) -> SignalResult:
        if job.inside_ir35 is None:
            return SignalResult(
                name="inside_ir35",
                value=None,
                weight=weight,
                contributed=False,
                note="IR35 status not specified",
            )
        if job.inside_ir35 is True:
            return SignalResult(
                name="inside_ir35",
                value=0.1,
                weight=weight,
                contributed=True,
                note="inside IR35 — significant penalty",
            )
        return SignalResult(
            name="inside_ir35",
            value=1.0,
            weight=weight,
            contributed=True,
            note="outside IR35",
        )

    def _client_type_signal(self, job: Job, weight: float) -> SignalResult:
        desc = job.description or ""
        if _DIRECT_CLIENT.search(desc):
            return SignalResult(
                name="client_type",
                value=1.0,
                weight=weight,
                contributed=True,
                note="direct client",
            )
        if _AGENCY_TO_CLIENT.search(desc):
            return SignalResult(
                name="client_type",
                value=0.5,
                weight=weight,
                contributed=True,
                note="agency-to-client",
            )
        return SignalResult(
            name="client_type",
            value=None,
            weight=weight,
            contributed=False,
            note="client type unclear",
        )

    def _stability_signal(self, company: Company, weight: float) -> SignalResult:
        """Minimal company stability check — only layoff flag (culture ignored for contracts)."""
        if company.layoff_flag:
            return SignalResult(
                name="company_stability",
                value=0.2,
                weight=weight,
                contributed=True,
                note="company has recent layoffs",
            )
        return SignalResult(
            name="company_stability",
            value=None,
            weight=weight,
            contributed=False,
            note="no layoff data or no layoffs",
        )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _parse_months(self, length_str: str) -> int | None:
        m = _MONTHS_RE.search(length_str)
        if not m:
            return None
        n = int(m.group(1))
        unit = m.group(2).lower()
        if unit.startswith("week"):
            return max(1, n // 4)
        if unit.startswith("year"):
            return n * 12
        return n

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

    def _weighted_average(self, signals: list[SignalResult]) -> float:
        active = [
            (s.value, s.weight)
            for s in signals
            if s.contributed and s.value is not None
        ]
        if not active:
            return 0.5
        total_w = sum(w for _, w in active)
        return sum(v * w for v, w in active) / total_w
