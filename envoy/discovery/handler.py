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
    is_duplicate,
    normalise_title,
    _source_rank,
)
from envoy.discovery.schemas import Job
from envoy.scoring.contract_classifier import classify_role_type, extract_contract_fields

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

        candidate = self._build_candidate_profile()

        for job in jobs:
            # Phase 2.3f: deterministic contract classification — must run before
            # _should_filter so the role_type filter can see the classified value.
            job.role_type = classify_role_type(job.title, job.description)
            if job.role_type in ("contract", "contract_to_hire"):
                cf = extract_contract_fields(job.description)
                if cf.get("day_rate"):
                    job.day_rate = cf["day_rate"]
                if cf.get("contract_length"):
                    job.contract_length = cf["contract_length"]
                if cf.get("inside_ir35") is not None:
                    job.inside_ir35 = cf["inside_ir35"]

            # Detect salary period — needed to annualise salary at scoring time
            if job.salary_min is not None or job.salary_max is not None:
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
            if is_duplicate(self._db, dedup_hash):
                result.duplicates += 1
                logger.debug(
                    "Duplicate job skipped: %s @ %s",
                    job.title,
                    job.company_name,
                    extra={"phase": "discovery", "action": "dedup_skip"},
                )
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
            )
            self._db.update_job_dedup_hash(job_id, dedup_hash, company.id)
            self._score_and_persist(job_id, job, company, candidate)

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
            roles=self._config.candidate.roles,
            locations=self._config.candidate.locations,
            remote_ok=self._config.candidate.remote_ok,
            skills=self._config.candidate.skills,
            role_types=self._config.candidate.role_types,
        )

    def _score_and_persist(self, job_id: int, job: "Job", company: "Company", candidate: "CandidateProfile") -> None:
        """Score job and persist result. Never raises."""
        try:
            from envoy.utils.currency import CurrencyConverter
            converter = CurrencyConverter(self._db)
            if job.role_type in ("contract", "contract_to_hire"):
                from envoy.scoring.contract_scorer import ContractScorer
                result = ContractScorer(self._config.scoring, converter=converter).score(
                    job, company, candidate
                )
            else:
                from envoy.scoring.scorer import JobScorer
                result = JobScorer(self._config.scoring, converter=converter).score(
                    job, company, candidate
                )

            # LLM fit adjustment — cache-first, never blocks scoring
            if result.status != "disqualified":
                try:
                    from envoy.scoring.llm_fit import compute_llm_fit, candidate_fit_hash
                    from envoy.scoring.schemas import SignalResult
                    c_hash = candidate_fit_hash(candidate)
                    cached = self._db.get_llm_score_cache(job_id, c_hash)
                    if cached is not None:
                        adj, reason = cached
                    else:
                        from envoy.llm.client import LLMClient
                        llm = LLMClient(self._config.llm.base_url, self._config.llm.model)
                        adj, reason = compute_llm_fit(job, company, candidate, llm)
                        self._db.save_llm_score_cache([(job_id, c_hash, adj, reason)])
                    if adj != 0.0:
                        result.signals.append(SignalResult(
                            name="llm_fit", value=adj, weight=0.0,
                            contributed=True, note=reason,
                        ))
                        result.final_score = max(0.0, min(1.0, result.final_score + adj))
                except Exception:
                    logger.warning(
                        "LLM fit skipped for job_id=%d",
                        job_id,
                        extra={"phase": "scoring", "action": "llm_fit_skip"},
                    )

            self._db.update_job_score(
                job_id=job_id,
                score=result.final_score,
                score_breakdown=result.breakdown_as_dict(),
                status=result.status,
                disqualify_reason=result.disqualify_reason,
            )
            if result.status != "disqualified" and company.id is not None:
                self._db.update_company_match_score(company.id, result.final_score)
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

        # Role type filter — only applies when candidate has expressed a preference
        # and classification was successful (unknown is never filtered here — LLM in
        # rescore_all() will attempt to resolve it).
        if candidate.role_types and job.role_type != "unknown":
            if job.role_type not in candidate.role_types:
                return True

        return False
