"""
Discovery handler — Phase 2.3.

Accepts a list[Job] from a single adapter run and processes each one:
  1. Filter against candidate preferences (role, location, remote)
  2. Deduplicate via SHA-256 hash
  3. Classify ATS type from apply URL
  4. Resolve or create company record
  5. Store board token on company if Greenhouse/Lever
  6. Persist job to database

Knows nothing about where jobs came from — that is the orchestrator's concern.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.candidate.profile import CandidateProfile
    from envoy.discovery.schemas import Company

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.ats_classifier import classify_ats, extract_board_token
from envoy.discovery.company import normalise_company_name, resolve_company
from envoy.discovery.dedup import (
    compute_dedup_hash,
    find_cross_source_duplicate,
    normalise_title,
    _source_rank,
)
from envoy.discovery.schemas import Job
from envoy.scoring.llm_fit import analyse_job_llm, candidate_fit_hash
from envoy.scoring.disqualifiers import check_disqualifiers

logger = logging.getLogger("envoy.discovery.handler")


@dataclass
class HandlerResult:
    source: str
    total: int
    new: int
    duplicates: int
    filtered: int
    companies_created: int
    companies_updated: int


class DiscoveryHandler:
    """Process a batch of jobs from a single adapter run."""

    def __init__(self, config: AppConfig, db: DatabaseTracker) -> None:
        self._config = config
        self._db = db

    def process(self, jobs: list[Job], source: str, skip_enrichment: bool = False) -> HandlerResult:
        """Filter, deduplicate, and persist *jobs* from *source*.

        Returns a HandlerResult with per-batch statistics.
        """
        result = HandlerResult(
            source=source,
            total=len(jobs),
            new=0,
            duplicates=0,
            filtered=0,
            companies_created=0,
            companies_updated=0,
        )

        from envoy.llm.client import build_llm_client
        llm = build_llm_client()

        candidate = self._build_candidate_profile()

        # Pre-compute salary floor conversions for currency-aware scoring
        self._floor_cache: dict[str, float] = {}
        if candidate.salary_floor and candidate.salary_currency:
            from envoy.candidate.salary import compute_and_store_floor_conversions, refresh_due
            if refresh_due(self._db):
                compute_and_store_floor_conversions(candidate, self._db)
            stored = self._db.get_salary_floor_conversions()
            if stored:
                self._floor_cache = {k: v[0] for k, v in stored.items()}

        # Currency converter for salary display conversion
        from envoy.utils.currency import CurrencyConverter
        _cand_currency = (getattr(candidate, "salary_currency", None) or "").upper()
        _converter = CurrencyConverter(self._db) if _cand_currency else None

        for job in jobs:
            # Role type classification + scoring happen together in _score_and_persist
            # via a single LLM call — no separate pre-classification step needed.

            # Detect salary period — needed to annualise salary at scoring time
            if (job.salary_min is not None or job.salary_max is not None) and job.salary_period is None:
                from envoy.scoring.salary_period import detect_salary_period
                job.salary_period = detect_salary_period(
                    f"{job.title} {job.description or ''}"
                )

            if self._should_filter(job, candidate):
                result.filtered += 1
                logger.debug(
                    "Filtered job: %s @ %s",
                    job.title,
                    job.company_name,
                    extra={"phase": "discovery", "action": "filter_skip"},
                )
                continue

            dedup_hash = compute_dedup_hash(job.company_name, job.title, job.apply_url)
            existing = self._db.get_job_by_dedup_hash(dedup_hash)
            if existing is not None:
                result.duplicates += 1
                logger.debug(
                    "Duplicate job skipped: %s @ %s",
                    job.title,
                    job.company_name,
                    extra={"phase": "discovery", "action": "dedup_skip"},
                )
                # Email alert bump: job already in DB but now confirmed via alert
                if job.source.endswith("_alert"):
                    self._db.mark_via_email_alert(existing["id"])
                continue

            ats_type = classify_ats(job.apply_url)
            board_token = extract_board_token(job.apply_url, ats_type)

            # Pre-check existence so we can distinguish created vs updated
            # regardless of whether enrichment runs and sets last_refreshed.
            is_new_company = self._is_new_company(job.company_name, job.company_domain)

            company = resolve_company(
                self._db, job.company_name, job.company_domain, self._config,
                skip_enrichment=skip_enrichment,
            )
            if is_new_company:
                result.companies_created += 1
            else:
                result.companies_updated += 1

            if board_token and company.id is not None:
                self._db.update_company_board_token(company.id, ats_type, board_token)

            # Convert salary to candidate's preferred currency for display
            _min_c = _max_c = None
            _conv_currency = None
            if _converter and job.currency and _cand_currency:
                jc = job.currency.upper()
                if job.salary_min is not None:
                    _min_c = int(round(_converter.convert(job.salary_min, jc, _cand_currency)))
                if job.salary_max is not None:
                    _max_c = int(round(_converter.convert(job.salary_max, jc, _cand_currency)))
                if _min_c is not None or _max_c is not None:
                    _conv_currency = _cand_currency

            job_id = self._db.upsert_job(
                source=job.source,
                external_id=job.external_id,
                title=job.title,
                company=job.company_name,
                location=job.location,
                remote=job.remote,
                url=job.url,
                apply_url=job.apply_url,
                ats_type=ats_type,
                salary_min=job.salary_min,
                salary_max=job.salary_max,
                salary_currency=job.currency,
                description=job.description,
                raw_json=job.raw,
                posted_at=job.posted_at.isoformat() if job.posted_at else None,
                role_type=job.role_type,
                day_rate=job.day_rate,
                contract_length=job.contract_length,
                inside_ir35=job.inside_ir35,
                salary_period=job.salary_period,
                salary_min_converted=_min_c,
                salary_max_converted=_max_c,
                salary_converted_currency=_conv_currency,
            )
            self._db.update_job_dedup_hash(job_id, dedup_hash, company.id)
            self._score_and_persist(job_id, job, company, candidate, llm)
            if job.source.endswith("_alert"):
                self._db.mark_via_email_alert(job_id)

            # Phase 10g: cross-source duplicate detection
            if job.posted_at and company.id is not None:
                dup = find_cross_source_duplicate(
                    self._db, company.id, job.source, job.title, job.posted_at
                )
                if dup == -1:
                    # New job is more canonical — mark matching inferior existing jobs
                    posted_at_iso = job.posted_at.date().isoformat()
                    new_norm = normalise_title(job.title)
                    new_rank = _source_rank(job.source)
                    for candidate_row in self._db.get_jobs_in_window(company.id, posted_at_iso):
                        if (
                            candidate_row["id"] != job_id
                            and candidate_row["source"] != job.source
                            and normalise_title(candidate_row["title"]) == new_norm
                            and _source_rank(candidate_row["source"]) > new_rank
                        ):
                            self._db.mark_job_canonical_duplicate(candidate_row["id"], job_id)
                            logger.debug(
                                "Cross-source dedup: job_id=%d (canonical, %s) supersedes job_id=%d (%s)",
                                job_id, job.source, candidate_row["id"], candidate_row["source"],
                                extra={"phase": "discovery", "action": "cross_source_dedup"},
                            )
                elif dup is not None:
                    # New job defers to an existing canonical job
                    self._db.mark_job_canonical_duplicate(job_id, dup)
                    result.duplicates += 1
                    logger.debug(
                        "Cross-source dedup: job_id=%d (%s) defers to job_id=%d",
                        job_id, job.source, dup,
                        extra={"phase": "discovery", "action": "cross_source_dedup"},
                    )

            result.new += 1

            # Emit live progress every 5 new jobs so the dashboard updates during slow enrichment
            if result.new % 5 == 0:
                try:
                    from envoy.events import emit
                    emit("discovery_progress", {
                        "adapter": source,
                        "new": result.new,
                        "duplicates": result.duplicates,
                        "filtered": result.filtered,
                    })
                except Exception:
                    pass

        return result

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _build_candidate_profile(self) -> "CandidateProfile":
        from envoy.candidate.profile import CandidateProfile, load_profile
        profile = load_profile(self._db)
        if profile is not None:
            return profile
        # No profile saved yet — seed filtering preferences from config
        return CandidateProfile(
            first_name="", last_name="", email="",
            locations=self._config.candidate.locations,
            remote_ok=self._config.candidate.remote_ok,
            skills=self._config.candidate.skills,
            role_types=self._config.candidate.role_types,
            salary_floor=self._config.candidate.salary_floor,
            salary_currency=self._config.candidate.salary_currency,
        )

    def _score_and_persist(self, job_id: int, job: "Job", company: "Company", candidate: "CandidateProfile", llm) -> None:
        """Single combined LLM call: classify role type, score fit, persist. Never raises."""
        try:
            floor_cache = getattr(self, "_floor_cache", {})

            # 1. Cheap disqualifier check — skip LLM if definitively unsuitable
            is_disq, reason = check_disqualifiers(job, company, candidate, floor_cache)
            if is_disq:
                breakdown = {
                    "final_score": 0.0,
                    "status": "disqualified",
                    "disqualify_reason": reason,
                    "llm_reasoning": None,
                    "signals": [],
                }
                self._db.update_job_score(
                    job_id=job_id, score=0.0, score_breakdown=breakdown,
                    status="disqualified", disqualify_reason=reason,
                )
                return

            # 2. Combined LLM call — role type + contract fields + fit score
            result = analyse_job_llm(job, company, candidate, llm, weights=self._config.scoring.weights)

            # Transient errors (rate limits, network failures) return a fallback
            # score of 0.5. Leave scored_at NULL so the job is picked up by
            # rescore_stale() on the next run.
            if result.get("_transient_error"):
                return

            # 3. Persist role type + contract fields + extracted skill tags
            self._db.update_job_role_type(
                job_id,
                result["role_type"],
                day_rate=result.get("day_rate"),
                contract_length=result.get("contract_length"),
                inside_ir35=result.get("inside_ir35"),
            )
            if result.get("skills"):
                self._db.update_job_tags(job_id, result["skills"])

            # 4. Persist score
            c_hash = candidate_fit_hash(candidate, weights=self._config.scoring.weights)
            breakdown = {
                "final_score":       result["score"],
                "fit_score":         result.get("fit_score"),
                "interview_score":   result.get("interview_score"),
                "status":            "active",
                "disqualify_reason": None,
                "llm_reasoning":     result.get("interview_reasoning", result["reasoning"]),
                "fit_reasoning":     result.get("fit_reasoning", ""),
                "signals":           [],
            }
            self._db.update_job_score(
                job_id=job_id,
                score=result["score"],
                score_breakdown=breakdown,
                status="active",
                disqualify_reason=None,
                scored_at=True,
                score_candidate_hash=c_hash,
            )
            if company.id is not None:
                self._db.update_company_match_score(company.id, result["score"])

        except Exception:
            logger.exception(
                "Scoring failed for job_id=%d — score left as NULL",
                job_id,
                extra={"phase": "scoring", "action": "score_error"},
            )

    def _is_new_company(self, company_name: str, domain: str | None) -> bool:
        """Return True if no existing record matches domain or normalised name."""
        if domain and self._db.get_company_by_domain(domain):
            return False
        normalised = normalise_company_name(company_name)
        if self._db.get_company_by_normalised_name(normalised):
            return False
        return True

    # ------------------------------------------------------------------
    # Filtering
    # ------------------------------------------------------------------

    def _should_filter(self, job: Job, candidate: "CandidateProfile") -> bool:
        """Return True if the job should be excluded from storage.

        Role-fit is assessed by the scorer (role_fit signal) rather than here —
        this filter only enforces hard location/remote and role-type constraints.
        """
        # Location / remote filter
        if not candidate.remote_ok:
            # Remote jobs are not acceptable
            if job.remote:
                return True
            # Non-remote jobs must match a candidate location (if locations configured)
            if candidate.locations and job.location:
                loc_lower = job.location.lower()
                if not any(loc.lower() in loc_lower for loc in candidate.locations):
                    return True

        return False
