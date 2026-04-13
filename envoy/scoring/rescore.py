"""Standalone rescore entry point.

Provides rescore_stale() for use by the dashboard settings route and any
other callers that need to trigger rescoring outside the orchestrator cycle.
"""

from __future__ import annotations

import logging
from pathlib import Path

logger = logging.getLogger("envoy.scoring.rescore")


def rescore_stale(config, db, force: bool = False) -> dict:
    """Re-score stale or hash-mismatched jobs using a two-stage LLM pipeline.

    Stage 1 (pre-filter): local Ollama — fast binary relevance check.
    Stage 2 (scorer):     Groq (llama-3.3-70b) — full quality scoring.
    Falls back to single-stage Ollama when Groq is unavailable.

    Args:
        config: AppConfig
        db:     DatabaseTracker
        force:  If True, re-score all non-disqualified jobs regardless of TTL/hash.

    Returns:
        {"rescored": int, "disqualified": int, "prefiltered": int, "suppressed": int, "failed": int}
    """
    import httpx as _httpx

    from envoy.candidate.profile import load_profile
    from envoy.candidate.salary import compute_and_store_floor_conversions, refresh_due, update_job_salary_conversions
    from envoy.llm.client import build_llm_client, GroqClient, LLMClient
    from envoy.scoring.llm_fit import analyse_job_llm, candidate_fit_hash, pre_filter_job_llm
    from envoy.scoring.disqualifiers import check_disqualifiers
    from envoy.scoring.utils import row_to_job, row_to_company

    profile = load_profile(db)
    if profile is None:
        logger.warning("rescore_stale: no candidate profile — skipping")
        return {"rescored": 0, "disqualified": 0, "prefiltered": 0, "suppressed": 0, "failed": 0}

    if refresh_due(db):
        compute_and_store_floor_conversions(profile, db)
    else:
        # Floor conversions are fresh but job converted salaries may be stale
        # (e.g. new jobs discovered since last refresh, or force=True rescore)
        update_job_salary_conversions(profile, db)

    c_hash = candidate_fit_hash(profile, weights=config.scoring.weights)
    ttl = config.scoring.score_ttl_days
    rows = db.get_stale_jobs(c_hash, ttl, force=force)
    if not rows:
        logger.info("rescore_stale: no stale jobs")
        return {"rescored": 0, "disqualified": 0, "prefiltered": 0, "suppressed": 0, "failed": 0}

    logger.info("rescore_stale: %d stale job(s) to process", len(rows))

    floor_cache = {k: v[0] for k, v in db.get_salary_floor_conversions().items()}

    # Stage 1 (pre-filter): always local Ollama — only active when scorer is Groq
    prefilter_llm: LLMClient | None = None
    try:
        _httpx.get(config.llm.base_url + "/api/tags", timeout=3.0)
        prefilter_llm = LLMClient(config.llm.base_url, config.llm.model)
        logger.info("rescore_stale: Ollama pre-filter enabled")
    except Exception:
        logger.info("rescore_stale: Ollama unreachable — pre-filter disabled")

    # Stage 2 (scorer): Groq → Ollama fallback → None
    scorer_llm = build_llm_client(config, db=db)
    if scorer_llm is None:
        if prefilter_llm:
            prefilter_llm.close()
        logger.warning("rescore_stale: no LLM available — skipping")
        return {"rescored": 0, "disqualified": 0, "prefiltered": 0, "suppressed": 0, "failed": 0}

    # Only pre-filter when the scorer is Groq; no point double-hitting local model
    use_prefilter = prefilter_llm is not None and isinstance(scorer_llm, GroqClient)
    if use_prefilter:
        logger.info("rescore_stale: two-stage scoring enabled (Ollama pre-filter + Groq scorer)")
    else:
        logger.info("rescore_stale: single-stage scoring (scorer=%s)", type(scorer_llm).__name__)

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

    rescored = disqualified = suppressed = prefiltered = failed = 0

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
                # Stage 1: local pre-filter (only when Groq is the scorer)
                if use_prefilter and not pre_filter_job_llm(job, profile, prefilter_llm):
                    _iw = float(getattr(config.scoring.weights, "interview_weight", 0.7))
                    breakdown = {
                        "final_score":      0.1,
                        "fit_score":        0.1,
                        "interview_score":  0.1,
                        "interview_weight": round(_iw, 2),
                        "status":           "active",
                        "disqualify_reason": None,
                        "llm_reasoning":    "pre-filter: rejected by local model",
                        "fit_reasoning":    "pre-filter: rejected by local model",
                        "signals": [
                            {"name": "fit_score",       "value": 0.1, "weight": round(1.0-_iw,2), "contributed": True, "note": "pre-filter"},
                            {"name": "interview_score", "value": 0.1, "weight": round(_iw,2),     "contributed": True, "note": "pre-filter"},
                        ],
                    }
                    db.update_job_score(
                        row["id"], 0.1, breakdown, "active", None,
                        scored_at=True, score_candidate_hash=c_hash,
                    )
                    prefiltered += 1
                    continue

                # Stage 2: full scoring
                result = analyse_job_llm(job, company, profile, scorer_llm, weights=config.scoring.weights)

                # Transient errors (rate limits, network failures) return a fallback
                # score of 0.5.  Do NOT update scored_at — leave the job stale so it
                # is retried on the next rescore run.
                if result.get("_transient_error"):
                    failed += 1
                    continue

                db.update_job_role_type(
                    row["id"],
                    result["role_type"],
                    day_rate=result.get("day_rate"),
                    contract_length=result.get("contract_length"),
                    inside_ir35=result.get("inside_ir35"),
                )
                iw = float(getattr(config.scoring.weights, "interview_weight", 0.7))
                fit_score = result.get("fit_score") or 0.0
                interview_score = result.get("interview_score") or 0.0
                breakdown = {
                    "final_score":      result["score"],
                    "fit_score":        fit_score,
                    "interview_score":  interview_score,
                    "interview_weight": round(iw, 2),
                    "status":           "active",
                    "disqualify_reason": None,
                    "llm_reasoning":    result.get("interview_reasoning", result.get("reasoning", "")),
                    "fit_reasoning":    result.get("fit_reasoning", ""),
                    "signals": [
                        {
                            "name":        "fit_score",
                            "value":       round(fit_score, 2),
                            "weight":      round(1.0 - iw, 2),
                            "contributed": True,
                            "note":        result.get("fit_reasoning", ""),
                        },
                        {
                            "name":        "interview_score",
                            "value":       round(interview_score, 2),
                            "weight":      round(iw, 2),
                            "contributed": True,
                            "note":        result.get("interview_reasoning", result.get("reasoning", "")),
                        },
                    ],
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
            failed += 1

    # Clean up clients
    if prefilter_llm:
        prefilter_llm.close()

    # Flush token usage to DB (Groq only — Ollama has no token accounting)
    if isinstance(scorer_llm, GroqClient):
        u = scorer_llm.session_usage
        if u["calls"] > 0:
            db.record_llm_usage(u["model"], u["input_tokens"], u["output_tokens"], u["calls"])
            logger.info(
                "rescore_stale: LLM spend — %d calls, %d in / %d out tokens, est. $%.4f",
                u["calls"], u["input_tokens"], u["output_tokens"],
                u["input_tokens"] * 0.59 / 1e6 + u["output_tokens"] * 0.79 / 1e6,
            )
    scorer_llm.close()

    logger.info(
        "rescore_stale: rescored=%d disqualified=%d prefiltered=%d suppressed=%d failed=%d",
        rescored, disqualified, prefiltered, suppressed, failed,
    )
    return {
        "rescored": rescored,
        "disqualified": disqualified,
        "prefiltered": prefiltered,
        "suppressed": suppressed,
        "failed": failed,
    }
