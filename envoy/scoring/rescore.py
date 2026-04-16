"""Standalone rescore entry point.

Provides rescore_stale() for use by the dashboard settings route and any
other callers that need to trigger rescoring outside the orchestrator cycle.

rescore_stale() is a fast deterministic-only pass —
it runs disqualifier checks and marks ineligible jobs; qualifying jobs are left
with scored_at=NULL so list_unscored_jobs() surfaces them for Claude to grade
via MCP (get_job_for_grading → save_grade).
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger("envoy.scoring.rescore")


def rescore_stale(config, db, force: bool = False) -> dict:
    """Run deterministic disqualifier checks on stale jobs.

    Disqualified jobs are persisted immediately.  Qualifying jobs are left
    with scored_at=NULL — they surface in list_unscored_jobs() for Claude
    to grade via the MCP grading tools.

    Args:
        config: AppConfig
        db:     DatabaseTracker
        force:  If True, re-process all non-disqualified jobs regardless of TTL/hash.

    Returns:
        {"rescored": int, "disqualified": int, "prefiltered": int, "suppressed": int, "failed": int}
    """
    from envoy.candidate.profile import load_profile
    from envoy.candidate.salary import compute_and_store_floor_conversions, refresh_due, update_job_salary_conversions
    from envoy.scoring.llm_fit import candidate_fit_hash
    from envoy.scoring.disqualifiers import check_disqualifiers
    from envoy.scoring.utils import row_to_job, row_to_company

    profile = load_profile(db)
    if profile is None:
        logger.warning("rescore_stale: no candidate profile — skipping")
        return {"rescored": 0, "disqualified": 0, "prefiltered": 0, "suppressed": 0, "failed": 0}

    if refresh_due(db):
        compute_and_store_floor_conversions(profile, db)
    else:
        update_job_salary_conversions(profile, db)

    c_hash = candidate_fit_hash(profile, weights=config.scoring.weights)
    ttl = config.scoring.score_ttl_days
    rows = db.get_stale_jobs(c_hash, ttl, force=force)
    if not rows:
        logger.info("rescore_stale: no stale jobs")
        return {"rescored": 0, "disqualified": 0, "prefiltered": 0, "suppressed": 0, "failed": 0}

    logger.info("rescore_stale: %d stale job(s) to process", len(rows))

    floor_cache = {k: v[0] for k, v in db.get_salary_floor_conversions().items()}

    # Auto-disable discovery sources with zero qualifying jobs (source_auto_disable).
    # This only affects future discovery — existing unscored jobs in DB are always scored
    # regardless of source health, so good jobs already fetched are not silently dropped.
    if getattr(config.scoring, "source_auto_disable", False):
        min_score = config.limits.min_match_score
        health = db.get_source_health(min_score, min_sample=100)
        dead_sources = {h["source"] for h in health if h["qualifying_count"] == 0}
        if dead_sources:
            logger.info(
                "Source auto-disable: zero qualifying jobs in %s — disabling discovery only",
                sorted(dead_sources),
            )
            all_settings = db.get_settings()
            for src in dead_sources:
                key = f"discovery.sources.{src}"
                if all_settings.get(key, True) is not False:
                    db.set_setting(key, False)
                    logger.info("Auto-disabled discovery source: %s", src)

    disqualified = pending_grading = prefiltered = failed = 0

    total = len(rows)
    from envoy.events import emit

    for i, row in enumerate(rows):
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
                # Leave scored_at=NULL — queued for LLM grading via get_job_for_grading + save_grade
                pending_grading += 1

            done = disqualified + pending_grading
            if done % 25 == 0:
                emit("scoring_progress", {
                    "rescored": 0,
                    "disqualified": disqualified,
                    "pending_grading": pending_grading,
                    "total": total,
                })

        except Exception:
            logger.exception("rescore_stale: failed for job id=%d", row["id"])
            failed += 1

    logger.info(
        "rescore_stale: disqualified=%d pending_grading=%d failed=%d",
        disqualified, pending_grading, failed,
    )
    return {
        "rescored": 0,
        "disqualified": disqualified,
        "pending_grading": pending_grading,
        "prefiltered": prefiltered,
        "suppressed": 0,
        "failed": failed,
    }
