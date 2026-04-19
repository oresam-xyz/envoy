"""Standalone rescore entry point.

Two-pass scoring pipeline:

1. rescore_stale()        — deterministic disqualifier pass (always runs).
                            Qualifying jobs are left with scored_at=NULL.

2. score_unscored_jobs()  — LLM scoring pass (runs when a ClaudeCliClient is
                            available, i.e. unattended systemd/FE context).
                            When triggered from an interactive Claude Code
                            session the LLM client is None and this step is
                            skipped; Claude grades via MCP tools instead
                            (get_job_for_grading → save_grade).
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
        return {"rescored": 0, "disqualified": 0, "pending_grading": 0, "prefiltered": 0, "suppressed": 0, "failed": 0}

    if refresh_due(db):
        compute_and_store_floor_conversions(profile, db)
    else:
        update_job_salary_conversions(profile, db)

    c_hash = candidate_fit_hash(profile, weights=config.scoring.weights)
    ttl = config.scoring.score_ttl_days
    rows = db.get_stale_jobs(c_hash, ttl, force=force)
    if not rows:
        logger.info("rescore_stale: no stale jobs")
        return {"rescored": 0, "disqualified": 0, "pending_grading": 0, "prefiltered": 0, "suppressed": 0, "failed": 0}

    logger.info("rescore_stale: %d stale job(s) to process", len(rows))

    floor_cache = {k: v[0] for k, v in db.get_salary_floor_conversions().items()}

    # Auto-disable discovery sources once fully scored with a low qualifying rate.
    # Fires only when ≥ 90% of a source's jobs are scored (coverage threshold), then
    # permanently disables any source whose qualifying rate is < 1%. No revive — a source
    # that fails the full evaluation stays disabled.
    _COVERAGE_THRESHOLD = 90.0
    _QUALIFYING_THRESHOLD = 1.0
    _EXCLUDED_SOURCES = {"inbound_email", "manual"}

    if getattr(config.scoring, "source_auto_disable", False):
        min_score = config.limits.min_match_score
        health = db.get_source_health(min_score)
        all_settings = db.get_settings()

        eligible = [
            h for h in health
            if not h["source"].endswith("_alert")
            and h["source"] not in _EXCLUDED_SOURCES
            and h["coverage_pct"] >= _COVERAGE_THRESHOLD
        ]

        dead_sources = {h["source"] for h in eligible if h["qualifying_rate"] < _QUALIFYING_THRESHOLD}
        if dead_sources:
            logger.info(
                "Source auto-disable: qualifying_rate < %.0f%% after ≥%.0f%% coverage — disabling %s",
                _QUALIFYING_THRESHOLD,
                _COVERAGE_THRESHOLD,
                sorted(dead_sources),
            )
            for src in dead_sources:
                key = f"discovery.sources.{src}"
                if all_settings.get(key, True) is not False:
                    db.set_setting(key, False)
                    logger.info(
                        "Auto-disabled discovery source: %s (coverage=%.0f%%, qualifying_rate=%.2f%%)",
                        src,
                        next(h["coverage_pct"] for h in eligible if h["source"] == src),
                        next(h["qualifying_rate"] for h in eligible if h["source"] == src),
                    )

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


def score_unscored_jobs(config, db, llm_client, batch_size: int = 300) -> dict:
    """LLM-score jobs that passed the deterministic disqualifier (scored_at IS NULL).

    Called by the orchestrator when self._llm is a live ClaudeCliClient
    (unattended systemd/FE context). Skipped entirely in interactive Claude
    Code sessions — Claude grades via get_job_for_grading + save_grade instead.

    Args:
        config:     AppConfig
        db:         DatabaseTracker
        llm_client: ClaudeCliClient instance (never None — callers guard this)
        batch_size: max jobs per invocation (default 300)

    Returns:
        {"rescored": int, "failed": int}
    """
    import threading
    from concurrent.futures import ThreadPoolExecutor, as_completed
    from envoy.candidate.profile import load_profile
    from envoy.scoring.llm_fit import analyse_job_llm, candidate_fit_hash
    from envoy.scoring.utils import row_to_job, row_to_company
    from envoy.events import emit

    profile = load_profile(db)
    if profile is None:
        logger.warning("score_unscored_jobs: no candidate profile — skipping")
        return {"rescored": 0, "failed": 0}

    c_hash = candidate_fit_hash(profile, weights=config.scoring.weights)
    iw = float(getattr(config.scoring.weights, "interview_weight", 0.7))

    rows = db._conn.execute(
        "SELECT j.*, c.glassdoor_rating, c.glassdoor_review_count, c.layoff_flag, "
        "c.layoff_date, c.layoff_size, c.headcount_trend, c.funding_stage, "
        "c.last_funding_date, c.eng_salary_p50, c.blacklisted, c.blacklist_reason, "
        "c.previously_applied, c.previous_application_outcome, c.data_sources, "
        "c.risk_signals, c.id AS company_obj_id, c.name AS company_obj_name, "
        "c.domain AS company_obj_domain "
        "FROM jobs j LEFT JOIN companies c ON j.company_id = c.id "
        "WHERE j.scored_at IS NULL AND j.status != 'disqualified' "
        "ORDER BY j.discovered_at DESC LIMIT ?",
        (batch_size,),
    ).fetchall()
    if not rows:
        logger.info("score_unscored_jobs: no unscored jobs")
        return {"rescored": 0, "failed": 0}

    logger.info("score_unscored_jobs: LLM-grading %d job(s) with 4 workers", len(rows))

    _db_lock = threading.Lock()
    rescored = failed = 0
    _counters_lock = threading.Lock()

    def _score_one(row) -> bool:
        job_id = row["id"]
        try:
            job     = row_to_job(row)
            company = row_to_company(row)

            result = analyse_job_llm(job, company, profile, llm_client, weights=config.scoring.weights)

            if result.get("_transient_error"):
                logger.warning("score_unscored_jobs: transient LLM error for job_id=%d — skipping", job_id)
                return False

            fit_score       = max(0.0, min(1.0, float(result.get("fit_score", 0.5))))
            interview_score = max(0.0, min(1.0, float(result.get("interview_score", 0.5))))
            final_score     = round(fit_score * (1.0 - iw) + interview_score * iw, 4)
            role_type       = result.get("role_type", "unknown")
            domain          = result.get("domain")

            breakdown = {
                "final_score":       final_score,
                "fit_score":         fit_score,
                "interview_score":   interview_score,
                "interview_weight":  round(iw, 2),
                "status":            "active",
                "disqualify_reason": None,
                "llm_reasoning":     result.get("interview_reasoning", ""),
                "fit_reasoning":     result.get("fit_reasoning", ""),
                "signals": [
                    {"name": "fit_score",       "value": round(fit_score, 2),       "weight": round(1.0 - iw, 2), "contributed": True, "note": result.get("fit_reasoning", "")},
                    {"name": "interview_score", "value": round(interview_score, 2), "weight": round(iw, 2),       "contributed": True, "note": result.get("interview_reasoning", "")},
                ],
            }

            with _db_lock:
                db.update_job_score(
                    job_id, final_score, breakdown, "active", None,
                    scored_at=True, score_candidate_hash=c_hash,
                )
                db.update_job_role_type(
                    job_id, role_type,
                    result.get("day_rate"),
                    result.get("contract_length"),
                    result.get("inside_ir35"),
                )
                if domain:
                    db.update_job_domain(job_id, domain)
                if row["company_obj_id"] is not None:
                    db.update_company_match_score(row["company_obj_id"], final_score)
            return True

        except Exception:
            logger.exception("score_unscored_jobs: failed for job_id=%d", job_id)
            return False

    with ThreadPoolExecutor(max_workers=4) as executor:
        futures = {executor.submit(_score_one, row): row["id"] for row in rows}
        for future in as_completed(futures):
            ok = future.result()
            with _counters_lock:
                if ok:
                    rescored += 1
                else:
                    failed += 1
                done = rescored + failed
            if done % 10 == 0:
                emit("scoring_progress", {"rescored": rescored, "pending_grading": len(rows) - done, "total": len(rows)})

    logger.info("score_unscored_jobs: rescored=%d failed=%d", rescored, failed)
    return {"rescored": rescored, "failed": failed}
