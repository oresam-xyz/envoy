"""Standalone rescore entry point.

Provides rescore_stale() for use by the dashboard settings route and any
other callers that need to trigger rescoring outside the orchestrator cycle.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger("envoy.scoring.rescore")


def rescore_stale(config, db, force: bool = False) -> dict:
    """Re-score stale or hash-mismatched jobs using a single LLM call per job.

    Args:
        config: AppConfig
        db:     DatabaseTracker
        force:  If True, re-score all non-disqualified jobs regardless of TTL/hash.

    Returns:
        {"rescored": int, "disqualified": int}
    """
    from envoy.candidate.profile import load_profile
    from envoy.candidate.salary import compute_and_store_floor_conversions, refresh_due
    from envoy.llm.client import LLMClient
    from envoy.scoring.llm_fit import analyse_job_llm, candidate_fit_hash
    from envoy.scoring.disqualifiers import check_disqualifiers
    from envoy.scoring.utils import row_to_job, row_to_company

    profile = load_profile(db)
    if profile is None:
        logger.warning("rescore_stale: no candidate profile — skipping")
        return {"rescored": 0, "disqualified": 0}

    if refresh_due(db):
        compute_and_store_floor_conversions(profile, db)

    c_hash = candidate_fit_hash(profile, weights=config.scoring.weights)
    ttl = config.scoring.score_ttl_days
    rows = db.get_stale_jobs(c_hash, ttl, force=force)
    if not rows:
        logger.info("rescore_stale: no stale jobs")
        return {"rescored": 0, "disqualified": 0}

    logger.info("rescore_stale: %d stale job(s) to process", len(rows))

    floor_cache = {k: v[0] for k, v in db.get_salary_floor_conversions().items()}
    llm = LLMClient(config.llm.base_url, config.llm.model)
    rescored = disqualified = 0

    total = len(rows)
    from envoy.events import emit

    for row in rows:
        try:
            job = row_to_job(row)
            company = row_to_company(row)

            is_disq, reason = check_disqualifiers(job, company, profile, floor_cache)
            if is_disq:
                breakdown = {
                    "final_score": 0.0,
                    "status": "disqualified",
                    "disqualify_reason": reason,
                    "llm_reasoning": None,
                    "signals": [],
                }
                db.update_job_score(
                    row["id"], 0.0, breakdown, "disqualified", reason,
                    scored_at=True, score_candidate_hash=c_hash,
                )
                disqualified += 1
            else:
                result = analyse_job_llm(job, company, profile, llm, weights=config.scoring.weights)

                db.update_job_role_type(
                    row["id"],
                    result["role_type"],
                    day_rate=result.get("day_rate"),
                    contract_length=result.get("contract_length"),
                    inside_ir35=result.get("inside_ir35"),
                )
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
                db.update_job_score(
                    row["id"], result["score"], breakdown, "active", None,
                    scored_at=True, score_candidate_hash=c_hash,
                )
                if company.id is not None:
                    db.update_company_match_score(company.id, result["score"])
                rescored += 1

            done = rescored + disqualified
            if done % 25 == 0:
                emit("scoring_progress", {
                    "rescored": rescored,
                    "disqualified": disqualified,
                    "total": total,
                })

        except Exception:
            logger.exception("rescore_stale: failed for job id=%d", row["id"])

    logger.info("rescore_stale: rescored=%d disqualified=%d", rescored, disqualified)
    return {"rescored": rescored, "disqualified": disqualified}
