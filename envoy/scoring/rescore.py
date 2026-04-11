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
    from envoy.llm.client import build_llm_client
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
    from envoy.llm.client import ClaudeCreditsExhaustedError

    llm = build_llm_client(config, db=db)
    if llm is None:
        logger.warning("rescore_stale: no LLM available — skipping")
        return {"rescored": 0, "disqualified": 0, "suppressed": 0}

    # Build suppressed source set (only when auto-disable is enabled)
    suppressed_sources: set[str] = set()
    if getattr(config.scoring, "source_auto_disable", False):
        min_score = config.limits.min_match_score
        health = db.get_source_health(min_score, min_sample=100)
        # Suppress sources with zero absolute qualifying jobs.
        # A noisy source that still contributes some qualifying jobs is worth keeping.
        suppressed_sources = {
            h["source"] for h in health
            if h["qualifying_count"] == 0
        }
        if suppressed_sources:
            logger.info(
                "Source suppression active (zero qualifying jobs): %s",
                sorted(suppressed_sources),
            )
            all_settings = db.get_settings()
            for src in suppressed_sources:
                key = f"discovery.sources.{src}"
                if all_settings.get(key, True) is not False:
                    db.set_setting(key, False)
                    logger.info("Auto-disabled discovery source: %s", src)

    rescored = disqualified = suppressed = failed = 0

    total = len(rows)
    from envoy.events import emit

    for i, row in enumerate(rows):
        try:
            job = row_to_job(row)
            company = row_to_company(row)

            if job.source in suppressed_sources:
                logger.debug(
                    "Skipping LLM score for suppressed source=%s job_id=%d",
                    job.source, row["id"],
                )
                suppressed += 1
                continue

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

        except ClaudeCreditsExhaustedError:
            remaining = rows[i:]
            db.set_setting("llm.claude_credits_exhausted", True)
            for r in remaining:
                db.enqueue_llm_task("llm_fit", job_id=r["id"])
            logger.warning(
                "rescore_stale: Claude credits exhausted — queued %d remaining job(s) and stopping",
                len(remaining),
            )
            break
        except Exception:
            logger.exception("rescore_stale: failed for job id=%d", row["id"])
            failed += 1

    # Flush token usage to DB (Claude only — Ollama has no token accounting)
    from envoy.llm.client import ClaudeClient
    if isinstance(llm, ClaudeClient):
        u = llm.session_usage
        if u["calls"] > 0:
            db.record_llm_usage(u["model"], u["input_tokens"], u["output_tokens"], u["calls"])
            logger.info(
                "rescore_stale: LLM spend — %d calls, %d in / %d out tokens, est. $%.4f",
                u["calls"], u["input_tokens"], u["output_tokens"],
                u["input_tokens"] * 0.80 / 1e6 + u["output_tokens"] * 4.00 / 1e6,
            )

    logger.info(
        "rescore_stale: rescored=%d disqualified=%d suppressed=%d failed=%d",
        rescored, disqualified, suppressed, failed,
    )
    return {"rescored": rescored, "disqualified": disqualified, "suppressed": suppressed, "failed": failed}
