"""LLM-primary job scoring — Phase 2.2b (redesigned).

Replaces deterministic signal computation with a single holistic LLM call that
reads the candidate's preference words (derived from slider positions), company
enrichment data, and the job description to produce a 0–1 fit score.

Results are cached in SQLite keyed on (job_id, candidate_fit_hash) so the LLM
is only called once per job per candidate+preference state.
"""

from __future__ import annotations

import hashlib
import json
import logging

logger = logging.getLogger("envoy.scoring.llm_fit")

# Skip LLM if the description is shorter than this — nothing useful to read
_MIN_DESCRIPTION_LENGTH = 100

# Characters sent to the LLM. Signal density drops sharply after the first
# section of any job description; keeping this bounded keeps prompts fast.
_DESCRIPTION_CHAR_LIMIT = 4000

# Maps each weight key to (low_label, mid_label, high_label).
# Must mirror the _weightScale in dashboard/frontend/src/views/SettingsView.vue.
_PREF_SCALE: dict[str, tuple[str, str, str]] = {
    "stability":             ("Startup OK",      "Balanced",       "Job security"),
    "culture":               ("Culture flex",    "Some fit",       "Strong culture"),
    "compensation":          ("Pay flexible",    "Fair pay",       "Top pay"),
    "funding":               ("Bootstrap OK",    "Some funding",   "Well funded"),
    "salary":                ("Floor flexible",  "Near floor",     "Must meet floor"),
    "recency":               ("Old posts OK",    "Somewhat fresh", "Fresh only"),
    "remote":                ("Office OK",       "Flexible",       "Remote first"),
    "rate_vs_market":        ("Below mkt OK",    "Market rate",    "Above market"),
    "contract_length_score": ("Short term OK",   "Medium term",    "Longer term"),
    "extension_likelihood":  ("Fixed term OK",   "Prefer extend",  "Must extend"),
    "ir35_penalty":          ("IR35 OK",         "Prefer outside", "Outside IR35"),
    "client_type":           ("Agency OK",       "No preference",  "Direct client"),
}


def _pref_word(key: str, value: float) -> str:
    """Return the plain-English preference label for a given slider value."""
    scale = _PREF_SCALE.get(key)
    if not scale:
        return ""
    if value < 0.33:
        return scale[0]
    if value > 0.66:
        return scale[2]
    return scale[1]


def preferences_to_words(weights) -> dict[str, str]:
    """Convert ScoringWeightsConfig to human-readable preference words.

    Each key maps to the plain-English word that describes where the candidate
    has positioned their slider (low/mid/high on the preference scale).
    """
    return {k: _pref_word(k, getattr(weights, k, 0.5)) for k in _PREF_SCALE}


def candidate_fit_hash(candidate, weights=None) -> str:
    """Stable 16-char hex key over the candidate fields + preferences.

    Changing skills, roles, years_of_experience, role_description, or any
    preference slider position invalidates cached LLM scores automatically.
    """
    parts: dict = {
        "skills":           sorted(candidate.skills or []),
        "roles":            sorted(candidate.roles or []),
        "yoe":              candidate.years_of_experience,
        "role_description": (getattr(candidate, "role_description", None) or "")[:200],
    }
    if weights is not None:
        parts["prefs"] = preferences_to_words(weights)
    return hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()[:16]


def compute_llm_fit(job, company, candidate, llm, weights=None) -> tuple[float, str]:
    """Ask the LLM to score how well this job fits the candidate.

    Returns ``(score: float, reasoning: str)`` where ``score`` is 0.0–1.0.

    The score is the *primary* final score — it is not an adjustment on top of
    a deterministic score. Hard disqualifiers (salary below floor, blacklisted
    company) are applied before this call and short-circuit it entirely.

    Returns ``(0.5, "skipped: ...")`` when description is too short, candidate
    profile is empty, or on any LLM error — never raises.
    """
    if not (candidate.skills or candidate.roles or getattr(candidate, "role_description", None)):
        return 0.5, "skipped: candidate profile not configured"

    desc = (job.description or "").strip()
    if len(desc) < _MIN_DESCRIPTION_LENGTH:
        return 0.5, "skipped: description too short"

    desc_trimmed = desc[:_DESCRIPTION_CHAR_LIMIT]

    # Build preference section
    prefs = preferences_to_words(weights) if weights else {}
    pref_lines = "\n".join(
        f"  - {k.replace('_', ' ').title()}: {v}"
        for k, v in prefs.items()
        if v
    )

    # Build company section
    company_lines = ""
    if company:
        parts = []
        if company.glassdoor_rating is not None:
            parts.append(
                f"Glassdoor: {company.glassdoor_rating}/5"
                + (f" ({company.glassdoor_review_count} reviews)" if company.glassdoor_review_count else "")
            )
        if company.layoff_risk:
            parts.append(f"Layoff risk: {company.layoff_risk}")
        if company.funding_stage:
            funded = f"last raised {company.last_funding_date}" if company.last_funding_date else "date unknown"
            parts.append(f"Funding: {company.funding_stage}, {funded}")
        if company.headcount_trend and str(company.headcount_trend) != "unknown":
            parts.append(f"Headcount trend: {company.headcount_trend}")
        if parts:
            company_lines = "\nCOMPANY DATA:\n" + "\n".join(f"  - {p}" for p in parts)

    salary_str = "not specified"
    if job.salary_min is not None or job.salary_max is not None:
        lo = job.salary_min or job.salary_max
        hi = job.salary_max or job.salary_min
        currency = job.currency or ""
        salary_str = f"{lo}–{hi} {currency}".strip()

    prompt = (
        "Score this job opportunity for a candidate from 0.0 to 1.0.\n\n"
        "CANDIDATE PREFERENCES (what they care about most):\n"
        f"{pref_lines}\n\n"
        "CANDIDATE:\n"
        f"  - Target roles: {', '.join(candidate.roles or [])}\n"
        f"  - Skills: {', '.join((candidate.skills or [])[:20])}\n"
        f"  - Experience: {candidate.years_of_experience} years\n"
        f"  - Looking for: {(getattr(candidate, 'role_description', None) or '')[:300]}\n"
        f"{company_lines}\n\n"
        f"JOB: {job.title} at {job.company_name}\n"
        f"Location: {job.location or 'unspecified'} | Remote: {job.remote}\n"
        f"Salary: {salary_str}\n"
        f"Role type: {job.role_type}\n\n"
        "DESCRIPTION:\n"
        f"{desc_trimmed}\n\n"
        "Evaluate: domain/profession relevance, tech stack alignment with candidate skills, "
        "seniority match, role quality, and alignment with stated preferences. "
        "A completely wrong domain (e.g. civil engineering for a software engineer) "
        "should score near 0. A strong match across all dimensions should score near 1.\n\n"
        'Return exactly: {"score": <float 0.0-1.0>, "reasoning": "<one sentence>"}'
    )

    schema = {
        "type": "object",
        "properties": {
            "score": {"type": "number", "minimum": 0.0, "maximum": 1.0},
            "reasoning": {"type": "string"},
        },
        "required": ["score", "reasoning"],
    }

    try:
        result = llm.complete_structured(prompt=prompt, schema=schema)
        score = float(result.get("score", 0.5))
        reasoning = result.get("reasoning", "")
        return max(0.0, min(1.0, score)), reasoning
    except Exception as exc:
        logger.warning("LLM fit check failed for job %r: %s", getattr(job, "external_id", "?"), exc)
        return 0.5, f"skipped: LLM error ({exc})"
