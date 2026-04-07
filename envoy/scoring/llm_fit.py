"""LLM-backed job fit signal — Phase 2.2b scorer extension.

Evaluates job description + candidate profile and returns a bounded adjustment
in {-0.10, -0.05, 0.00, +0.05, +0.10} that is applied to the deterministic
final_score. The LLM reads what the deterministic scorer cannot: tech stack
alignment, seniority match, role quality, and red flags in the description.

Results are cached in SQLite keyed on (job_id, candidate_fit_hash) so the
LLM is only called once per job per candidate profile state.
"""

from __future__ import annotations

import hashlib
import json
import logging

logger = logging.getLogger("envoy.scoring.llm_fit")

# Categorical fit level → score adjustment mapping
_FIT_LEVELS: dict[str, float] = {
    "excellent":  0.10,
    "good":       0.05,
    "neutral":    0.00,
    "poor":      -0.05,
    "bad":       -0.10,
}

# Skip LLM if the description is shorter than this — nothing useful to read
_MIN_DESCRIPTION_LENGTH = 100

# Characters sent to the LLM (~1000 tokens). Signal density drops sharply after
# the first section of any job description; keeping this short keeps prompts fast.
_DESCRIPTION_CHAR_LIMIT = 4000


def candidate_fit_hash(candidate) -> str:
    """Stable 16-char hex key over the candidate fields that affect LLM fit.

    Changing skills, roles, or years_of_experience invalidates cached entries
    automatically (different key → cache miss → recompute).
    """
    key = json.dumps(
        {
            "skills": sorted(candidate.skills or []),
            "roles":  sorted(candidate.roles or []),
            "yoe":    candidate.years_of_experience,
        },
        sort_keys=True,
    )
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def compute_llm_fit(job, company, candidate, llm) -> tuple[float, str]:
    """Ask the LLM how well this job fits the candidate.

    Returns ``(adjustment: float, reasoning: str)``.

    ``adjustment`` is one of {-0.10, -0.05, 0.00, +0.05, +0.10}.
    Returns ``(0.0, "skipped: ...")`` when description is too short or
    on any LLM error — never raises.
    """
    if not (candidate.skills or candidate.roles):
        return 0.0, "skipped: candidate skills and roles not configured"

    desc = (job.description or "").strip()
    if len(desc) < _MIN_DESCRIPTION_LENGTH:
        return 0.0, "skipped: description too short"

    desc_trimmed = desc[:_DESCRIPTION_CHAR_LIMIT]

    candidate_ctx = {
        "target_roles":        candidate.roles,
        "skills":              candidate.skills,
        "years_of_experience": candidate.years_of_experience,
        "salary_floor":        candidate.salary_floor,
        "salary_currency":     candidate.salary_currency,
    }
    job_ctx = {
        "title":    job.title,
        "company":  (company.name if company.name else None) or job.company_name,
        "location": job.location,
        "remote":   job.remote,
    }

    try:
        result = llm.complete_structured(
            prompt=(
                f"Candidate profile:\n{json.dumps(candidate_ctx, indent=2)}\n\n"
                f"Job:\n{json.dumps(job_ctx, indent=2)}\n\n"
                f"Job description:\n{desc_trimmed}\n\n"
                "Assess the fit between this candidate and job. Be honest and critical — "
                "most jobs are not excellent fits. Evaluate: "
                "(1) technology stack alignment with candidate skills, "
                "(2) seniority level match with candidate experience, "
                "(3) whether this is a genuine opportunity or a low-quality/vague posting, "
                "(4) any red flags such as unrealistic requirements, agency double-posting, "
                "or contract-to-hire disguised as permanent."
            ),
            schema={
                "type": "object",
                "properties": {
                    "fit_level": {
                        "type": "string",
                        "enum": list(_FIT_LEVELS.keys()),
                        "description": (
                            "excellent = strong stack match, right seniority, no flags (+0.10); "
                            "good = decent match, minor uncertainty (+0.05); "
                            "neutral = mixed signals or cannot determine (0.00); "
                            "poor = wrong stack or seniority, some concerns (-0.05); "
                            "bad = clear mismatch or major red flags (-0.10)"
                        ),
                    },
                    "reasoning": {
                        "type": "string",
                        "description": "One concise sentence explaining the fit level",
                    },
                },
                "required": ["fit_level", "reasoning"],
            },
        )
        fit = result.get("fit_level", "neutral")
        if fit not in _FIT_LEVELS:
            fit = "neutral"
        adjustment = _FIT_LEVELS[fit]
        reasoning = result.get("reasoning", "")
        return adjustment, reasoning
    except Exception as exc:
        logger.warning("LLM fit check failed for job %r: %s", job.external_id, exc)
        return 0.0, f"skipped: LLM error ({exc})"
