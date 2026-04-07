"""
Deterministic job scoring engine — Phase 2.2b.

Consumes Company enrichment data and Job fields to produce a numeric score
for every (job, company, candidate) triple. No LLM calls.

# TODO Phase 4c: LLM adjustment (±0.1 bounded nudge on final_score)
"""

from __future__ import annotations

import logging
import math
import re
from datetime import date, datetime, timezone

from typing import TYPE_CHECKING

from envoy.config import ScoringConfig
from envoy.discovery.schemas import Company, HeadcountTrend, Job
from envoy.candidate.profile import CandidateProfile
from envoy.scoring.schemas import (
    ScoringResult,
    SignalResult,
)

if TYPE_CHECKING:
    from envoy.utils.currency import CurrencyConverter

logger = logging.getLogger("envoy.scoring.scorer")

# Matches salary/rate data that sometimes ends up in the location field
# (e.g. "R350.00 - R400.00 per hour", "R100 per month", "R70,000 - R90,000 per month")
_SALARY_LOC_RE = re.compile(
    r"r\s*[\d,.]|per\s+(?:hour|month|annum|day)\b",
    re.IGNORECASE,
)

_DOMAIN_KEYWORDS: dict[str, list[str]] = {
    "swe":  ["engineer", "developer", "programmer", "architect", "devops", "sre",
             "backend", "frontend", "fullstack", "full stack", "full-stack"],
    "ba":   ["business analyst", "systems analyst", "functional analyst",
             "product analyst", "business analysis"],
    "pm":   ["project manager", "programme manager", "program manager",
             "scrum master", "delivery manager", "agile coach", "product manager"],
    "data": ["data analyst", "data scientist", "data engineer", "ml engineer",
             "machine learning", "analytics engineer"],
    "mgmt": ["engineering manager", "head of engineering", "vp of engineering",
             "director of engineering", "tech lead manager"],
}

_FUNDING_STAGE_SCORES: dict[str, float] = {
    "pre_seed": 0.40,
    "seed":     0.40,
    "series_a": 0.65,
    "series_b": 0.75,
    "series_c": 0.85,
    "public":   0.90,
    "unknown":  0.50,
}


def _normalize_funding_stage(stage: str | None) -> str:
    """Lowercase, strip, replace hyphens and spaces with underscores."""
    if not stage:
        return "unknown"
    s = stage.lower().strip().replace("-", "_").replace(" ", "_")
    # Treat anything series-c or beyond as series_c+
    if s.startswith("series_") and s > "series_c":
        return "series_c"
    return s


def _months_ago(d: date | None) -> float | None:
    """Return approximate months between today and *d*, or None."""
    if d is None:
        return None
    today = datetime.now(timezone.utc).date()
    delta_days = (today - d).days
    return delta_days / 30.44


def _days_ago(dt: datetime | None) -> float | None:
    if dt is None:
        return None
    now = datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return (now - dt).total_seconds() / 86400


class JobScorer:
    """Score a (job, company, candidate) triple deterministically."""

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
        """Entry point. Never raises — exceptions return score=0.0."""
        try:
            return self._score(job, company, candidate)
        except Exception:
            logger.exception(
                "Unhandled error scoring job=%s company=%s",
                job.external_id,
                company.name,
            )
            return ScoringResult(
                company_score=0.0,
                job_score=0.0,
                final_score=0.0,
            )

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
        blend = self._config.company_job_blend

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

        # 2. Company signals
        stability_sig = self._stability_signal(company, w.stability)
        culture_sig   = self._culture_signal(company, w.culture)
        comp_sal_sig  = self._company_salary_signal(company, candidate, w.compensation)
        funding_sig   = self._funding_signal(company, w.funding)
        company_signals = [stability_sig, culture_sig, comp_sal_sig, funding_sig]
        company_score = self._weighted_average(company_signals)

        # 3. Job signals
        salary_sig   = self._salary_signal(job, candidate, company, w.salary)
        recency_sig  = self._recency_signal(job, w.recency)
        remote_sig   = self._remote_signal(job, candidate, w.remote)
        role_fit_sig = self._role_fit_signal(job, candidate, w.role_fit)
        job_signals  = [salary_sig, recency_sig, remote_sig, role_fit_sig]
        job_score = self._weighted_average(job_signals)

        # 4. Blend
        final_score = blend * company_score + (1 - blend) * job_score

        return ScoringResult(
            company_score=company_score,
            job_score=job_score,
            final_score=final_score,
            signals=company_signals + job_signals,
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
            # Unknown/placeholder locations: don't disqualify — we'll apply and find out
            _UNKNOWN_LOCATIONS = {"undisclosed", "n/a", "na", "unknown", "tbc", "tbd", "various"}
            if _SALARY_LOC_RE.search(loc_lower):
                pass  # salary/rate data in location field — treat as unknown
            elif loc_lower not in _UNKNOWN_LOCATIONS:
                # Bidirectional substring match: "South Africa" matches "Cape Town" because
                # Cape Town is in South Africa, and "Cape Town, South Africa" matches "Cape Town".
                if not any(
                    loc.lower() in loc_lower or loc_lower in loc.lower()
                    for loc in candidate.locations
                ):
                    return "location_mismatch"

        return None

    # ------------------------------------------------------------------
    # Company signals
    # ------------------------------------------------------------------

    def _stability_signal(self, company: Company, weight: float) -> SignalResult:
        has_layoff_data = company.layoff_flag or company.layoff_date is not None
        has_trend = company.headcount_trend != HeadcountTrend.UNKNOWN

        if not has_layoff_data and not has_trend:
            return SignalResult(
                name="stability",
                value=None,
                weight=weight,
                contributed=False,
                note="no layoff or trend data",
            )

        # Base score from layoff data
        if not company.layoff_flag and not has_layoff_data:
            base = 0.55  # no info, treat as unknown
            note_parts = ["no layoff info"]
        elif not company.layoff_flag:
            base = 1.0
            note_parts = ["no layoffs"]
        else:
            months = _months_ago(company.layoff_date)
            if months is None:
                base = 0.15
                note_parts = ["layoff, date unknown"]
            elif months < 12:
                base = 0.05
                note_parts = [f"layoff {months:.0f} months ago"]
            elif months < 24:
                base = 0.20
                note_parts = [f"layoff {months:.0f} months ago"]
            else:
                base = 0.40
                note_parts = [f"layoff {months:.0f} months ago"]

        # Headcount trend modifiers
        trend = company.headcount_trend
        if trend == HeadcountTrend.SHRINKING:
            base *= 0.7
            note_parts.append("shrinking")
        elif trend == HeadcountTrend.GROWING and not company.layoff_flag:
            base = 1.0
            note_parts = ["growing, no layoffs"]
        elif trend == HeadcountTrend.STABLE and not company.layoff_flag:
            base = max(base, 0.75)
            if "no layoffs" in note_parts:
                note_parts = ["stable, no layoffs"]

        return SignalResult(
            name="stability",
            value=base,
            weight=weight,
            contributed=True,
            note=", ".join(note_parts),
        )

    def _culture_signal(self, company: Company, weight: float) -> SignalResult:
        if company.glassdoor_rating is None:
            return SignalResult(
                name="culture",
                value=None,
                weight=weight,
                contributed=False,
                note="no Glassdoor rating",
            )
        review_count = company.glassdoor_review_count or 0
        confidence = math.sqrt(min(review_count, 100)) / 10
        raw_value = company.glassdoor_rating / 5.0
        value = raw_value * confidence + 0.5 * (1 - confidence)
        note = (
            f"{company.glassdoor_rating:.1f} stars, "
            f"{review_count} reviews (confidence {confidence:.2f})"
        )
        return SignalResult(
            name="culture",
            value=value,
            weight=weight,
            contributed=True,
            note=note,
        )

    def _company_salary_signal(
        self,
        company: Company,
        candidate: CandidateProfile,
        weight: float,
    ) -> SignalResult:
        p50 = company.eng_salary_p50
        floor = candidate.salary_floor or 0
        if p50 is None or floor == 0:
            return SignalResult(
                name="company_compensation",
                value=None,
                weight=weight,
                contributed=False,
                note="no salary data or floor not set",
            )
        if p50 > floor * 1.3:
            value = 1.0
        elif p50 > floor * 1.1:
            value = 0.8
        elif p50 >= floor:
            value = 0.6
        else:
            value = 0.2
        return SignalResult(
            name="company_compensation",
            value=value,
            weight=weight,
            contributed=True,
            note=f"p50={p50}, floor={floor}",
        )

    def _funding_signal(self, company: Company, weight: float) -> SignalResult:
        if company.funding_stage is None and company.last_funding_date is None:
            return SignalResult(
                name="funding",
                value=None,
                weight=weight,
                contributed=False,
                note="no funding data",
            )
        stage_key = _normalize_funding_stage(company.funding_stage)
        base = _FUNDING_STAGE_SCORES.get(stage_key, _FUNDING_STAGE_SCORES["unknown"])

        months = _months_ago(company.last_funding_date)
        if months is None:
            recency_mult = 0.85
        elif months < 12:
            recency_mult = 1.0
        elif months < 24:
            recency_mult = 0.9
        elif months < 36:
            recency_mult = 0.75
        else:
            recency_mult = 0.6

        value = base * recency_mult
        note = f"stage={company.funding_stage or 'unknown'}"
        if months is not None:
            note += f", funded {months:.0f} months ago"
        return SignalResult(
            name="funding",
            value=value,
            weight=weight,
            contributed=True,
            note=note,
        )

    # ------------------------------------------------------------------
    # Job signals
    # ------------------------------------------------------------------

    def _salary_signal(
        self,
        job: Job,
        candidate: CandidateProfile,
        company: Company,
        weight: float,
    ) -> SignalResult:
        floor = candidate.salary_floor or 0
        if floor == 0:
            return SignalResult(
                name="salary",
                value=None,
                weight=weight,
                contributed=False,
                note="salary floor not configured",
            )

        salary_min = job.salary_min
        salary_max = job.salary_max
        job_currency = job.currency

        # Fallback: use company p50 as a proxy
        if salary_min is None and salary_max is None:
            p50 = company.eng_salary_p50
            if p50 is None:
                return SignalResult(
                    name="salary",
                    value=None,
                    weight=weight,
                    contributed=False,
                    note="no job salary and no company p50",
                )
            salary_min = p50
            salary_max = p50
            job_currency = None  # p50 currency unknown, skip conversion

        # Annualise job salary before comparing against the annual floor.
        from envoy.scoring.salary_period import to_annual
        period = job.salary_period
        if salary_min is not None:
            salary_min = to_annual(salary_min, period)
        if salary_max is not None:
            salary_max = to_annual(salary_max, period)

        # Convert the candidate's floor into the job's currency for comparison.
        # Job salary values stay in their native currency.
        floor_jc = self._floor_in_currency(job_currency, floor, candidate.salary_currency)

        if salary_min is not None and salary_min > floor_jc * 1.2:
            value = 1.0
        elif salary_min is not None and salary_min >= floor_jc:
            value = 0.7
        elif salary_max is not None and salary_max >= floor_jc:
            value = 0.4
        elif salary_max is not None and salary_max < floor_jc:
            value = 0.0
        else:
            return SignalResult(
                name="salary",
                value=None,
                weight=weight,
                contributed=False,
                note="insufficient salary data",
            )

        cand_currency = candidate.salary_currency
        currency_note = (
            f" (floor converted {cand_currency}→{job_currency})"
            if job_currency and cand_currency and job_currency != cand_currency
            else ""
        )
        return SignalResult(
            name="salary",
            value=value,
            weight=weight,
            contributed=True,
            note=f"min={salary_min}, max={salary_max}, floor={floor}{currency_note}",
        )

    def _recency_signal(self, job: Job, weight: float) -> SignalResult:
        days = _days_ago(job.posted_at)
        if days is None:
            return SignalResult(
                name="recency",
                value=None,
                weight=weight,
                contributed=False,
                note="posted_at not set",
            )
        if days < 1:
            value = 1.0
        elif days < 2:
            value = 0.8
        elif days < 3:
            value = 0.6
        elif days <= 7:
            value = 0.4
        else:
            value = 0.2
        return SignalResult(
            name="recency",
            value=value,
            weight=weight,
            contributed=True,
            note=f"{days:.1f} days old",
        )

    def _remote_signal(
        self, job: Job, candidate: CandidateProfile, weight: float
    ) -> SignalResult:
        if job.remote and candidate.remote_ok:
            value = 1.0
            note = "remote + remote_ok"
        elif job.remote and not candidate.remote_ok:
            value = 0.5
            note = "remote but candidate prefers on-site"
        elif not job.remote and job.location and candidate.locations:
            loc_lower = job.location.lower()
            if any(
                loc.lower() in loc_lower or loc_lower in loc.lower()
                for loc in candidate.locations
            ):
                value = 0.7
                note = f"on-site, location matches ({job.location})"
            else:
                value = 0.2
                note = f"on-site, location mismatch ({job.location})"
        else:
            value = 0.2
            note = "on-site, no location match"
        return SignalResult(
            name="remote",
            value=value,
            weight=weight,
            contributed=True,
            note=note,
        )

    def _role_fit_signal(self, job: Job, candidate: CandidateProfile, weight: float) -> SignalResult:
        if not candidate.roles:
            return SignalResult(
                name="role_fit",
                value=None,
                weight=weight,
                contributed=False,
                note="roles not configured",
            )

        # Derive candidate's domain set from their own role titles
        candidate_domains: set[str] = set()
        for role in candidate.roles:
            role_lower = role.lower()
            for domain, keywords in _DOMAIN_KEYWORDS.items():
                if any(kw in role_lower for kw in keywords):
                    candidate_domains.add(domain)
                    break

        if not candidate_domains:
            return SignalResult(
                name="role_fit",
                value=None,
                weight=weight,
                contributed=False,
                note="no recognisable domains in candidate roles",
            )

        title_lower = job.title.lower()
        matched_domain: str | None = None
        for domain, keywords in _DOMAIN_KEYWORDS.items():
            if any(kw in title_lower for kw in keywords):
                matched_domain = domain
                break

        if matched_domain is None:
            return SignalResult(
                name="role_fit",
                value=None,
                weight=weight,
                contributed=False,
                note=f"title domain ambiguous: {job.title!r}",
            )

        if matched_domain in candidate_domains:
            return SignalResult(
                name="role_fit",
                value=1.0,
                weight=weight,
                contributed=True,
                note=f"domain={matched_domain} matches candidate domains",
            )
        return SignalResult(
            name="role_fit",
            value=0.1,
            weight=weight,
            contributed=True,
            note=f"domain={matched_domain} not in candidate domains {sorted(candidate_domains)}",
        )

    # ------------------------------------------------------------------
    # Currency helpers
    # ------------------------------------------------------------------

    def _floor_in_currency(
        self,
        job_currency: str | None,
        raw_floor: float,
        candidate_currency: str | None,
    ) -> float:
        """Return the candidate's salary floor expressed in *job_currency*.

        Lookup order:
        1. Pre-computed floor_cache (populated before the scoring loop) — zero API calls.
        2. On-the-fly conversion via self._converter — fallback for unit tests or
           first-run edge cases where the cache hasn't been populated yet.
        3. Raw floor unchanged — if no currency info or no converter available.
        """
        if job_currency:
            cached = self._floor_cache.get(job_currency.upper())
            if cached is not None:
                return cached
        # Fallback: convert floor from candidate currency to job currency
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
        """Convert *amount* to the candidate's currency if a converter is available.

        Kept for backwards-compatibility with external callers and tests.
        """
        if not from_currency or not to_currency:
            return amount
        if from_currency.upper() == to_currency.upper():
            return amount
        if self._converter is None:
            return amount
        return self._converter.convert(amount, from_currency, to_currency)

    # ------------------------------------------------------------------
    # Weighted average helper
    # ------------------------------------------------------------------

    def _weighted_average(self, signals: list[SignalResult]) -> float:
        """Average over contributed signals only, re-normalising weights.

        Returns 0.5 (neutral) if no signals contributed.
        """
        active = [
            (s.value, s.weight)
            for s in signals
            if s.contributed and s.value is not None
        ]
        if not active:
            return 0.5
        total_w = sum(w for _, w in active)
        return sum(v * w for v, w in active) / total_w
