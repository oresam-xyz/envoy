"""LLM-primary job scoring — Phase 2.2b (redesigned).

Single combined LLM call per job that:
  - scores candidate fit (0.0–1.0)
  - classifies role_type (permanent / contract / contract_to_hire / unknown)
  - extracts contract fields (day_rate, contract_length, inside_ir35)

Entry point: analyse_job_llm(job, company, candidate, llm, weights=None) -> dict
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


def analyse_job_llm(job, company, candidate, llm, weights=None) -> dict:
    """Single combined LLM call: score fit AND classify role type.

    Returns a dict with keys:
        role_type      str  — "permanent" | "contract" | "contract_to_hire" | "unknown"
        day_rate       int | None
        contract_length str | None
        inside_ir35    bool | None
        score          float — 0.0–1.0
        reasoning      str   — one-sentence explanation

    Never raises. Returns safe defaults on any failure.
    """
    _FALLBACK = {
        "role_type": "unknown",
        "day_rate": None,
        "contract_length": None,
        "inside_ir35": None,
        "score": 0.5,
        "reasoning": "",
        "skills": [],
    }

    if not (candidate.skills or candidate.roles or getattr(candidate, "role_description", None)):
        return {**_FALLBACK, "reasoning": "skipped: candidate profile not configured"}

    desc = (job.description or "").strip()
    if len(desc) < _MIN_DESCRIPTION_LENGTH:
        return {**_FALLBACK, "reasoning": "skipped: description too short"}

    desc_trimmed = desc[:_DESCRIPTION_CHAR_LIMIT]

    # Build preference section
    prefs = preferences_to_words(weights) if weights else {}
    pref_lines = "\n".join(
        f"  - {k.replace('_', ' ').title()}: {v}"
        for k, v in prefs.items()
        if v
    )

    # Build company section — risk_signals first
    company_lines = ""
    if company:
        parts = []
        if company.risk_signals:
            signal_lines = []
            for s in company.risk_signals[:5]:
                if s.get("confidence", 0) >= 0.6:
                    date_str = f" ({s['date']})" if s.get("date") else ""
                    signal_lines.append(
                        f"  {s['valence'].upper()} [{s['severity']}]{date_str}: {s['label']}"
                    )
            if signal_lines:
                parts.append("Recent news signals:\n" + "\n".join(signal_lines))
        if company.glassdoor_rating is not None:
            parts.append(
                f"Glassdoor: {company.glassdoor_rating}/5"
                + (f" ({company.glassdoor_review_count} reviews)" if company.glassdoor_review_count else "")
            )
        if company.layoff_flag:
            date_str = f" (date: {company.layoff_date})" if company.layoff_date else ""
            parts.append(f"Layoff history: yes{date_str}")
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

    candidate_locations = getattr(candidate, "locations", None) or []
    remote_ok = getattr(candidate, "remote_ok", True)
    location_line = (
        f"  - Locations: {', '.join(candidate_locations)} | Remote ok: {remote_ok}"
        if candidate_locations else
        f"  - Remote ok: {remote_ok}"
    )

    prompt = (
        "Analyse this job listing for a candidate. Return a JSON object.\n\n"
        "CANDIDATE PREFERENCES (what they care about most):\n"
        f"{pref_lines}\n\n"
        "CANDIDATE:\n"
        f"  - Target roles: {', '.join(candidate.roles or [])}\n"
        f"  - Skills: {', '.join((candidate.skills or [])[:20])}\n"
        f"  - Experience: {candidate.years_of_experience} years\n"
        f"  - Looking for: {(getattr(candidate, 'role_description', None) or '')[:300]}\n"
        f"{location_line}\n"
        f"{company_lines}\n\n"
        f"JOB: {job.title} at {job.company_name}\n"
        f"Location: {job.location or 'unspecified'} | Remote: {job.remote}\n"
        f"Salary: {salary_str}\n\n"
        "DESCRIPTION:\n"
        f"{desc_trimmed}\n\n"
        "Tasks:\n"
        "1. SCORE (0.0–1.0): evaluate domain/profession relevance, tech stack alignment, "
        "seniority match, role quality, alignment with stated preferences, and location compatibility "
        "(if the job is on-site and not in a location the candidate can work from, score lower). "
        "A completely wrong domain scores near 0; a strong match across all dimensions scores near 1.\n"
        "2. REASONING: one sentence explaining the score.\n"
        "3. ROLE TYPE: most jobs are permanent. Use 'permanent' unless the description explicitly mentions "
        "contract, freelance, day rate, outside IR35, B2B, fixed term, or a specific engagement length "
        "(e.g. '6 month contract'). Use 'contract_to_hire' only if the listing says temp-to-perm or "
        "contract with view to hire. 'unknown' must be rare — only for listings that cannot be classified "
        "even after reading the full text.\n"
        "4. CONTRACT FIELDS (only if contract/freelance): "
        "day_rate as integer with no currency symbol (null if not stated), "
        "contract_length e.g. '6 months' (null if not stated), "
        "inside_ir35: true=inside IR35, false=outside, null=not applicable.\n"
        "5. SKILLS: list up to 15 specific technical skills, tools, or technologies "
        "explicitly required or strongly preferred (e.g. Python, React, Kubernetes, dbt). "
        "Use short canonical names. Omit soft skills and generic terms like 'communication'."
    )

    schema = {
        "type": "object",
        "properties": {
            "score":           {"type": "number", "minimum": 0.0, "maximum": 1.0},
            "reasoning":       {"type": "string"},
            "role_type":       {"type": "string", "enum": ["permanent", "contract", "contract_to_hire", "unknown"]},
            "day_rate":        {"type": ["integer", "null"]},
            "contract_length": {"type": ["string", "null"]},
            "inside_ir35":     {"type": ["boolean", "null"]},
            "skills":          {"type": "array", "items": {"type": "string"}, "maxItems": 15},
        },
        "required": ["score", "reasoning", "role_type"],
    }

    try:
        result = llm.complete_structured(prompt=prompt, schema=schema)
        raw_skills = result.get("skills") or []
        skills = [s.strip() for s in raw_skills if isinstance(s, str) and s.strip()][:15]
        return {
            "role_type":       result.get("role_type", "unknown"),
            "day_rate":        result.get("day_rate"),
            "contract_length": result.get("contract_length"),
            "inside_ir35":     result.get("inside_ir35"),
            "score":           max(0.0, min(1.0, float(result.get("score", 0.5)))),
            "reasoning":       result.get("reasoning", ""),
            "skills":          skills,
        }
    except Exception as exc:
        logger.warning("LLM analysis failed for job %r: %s", getattr(job, "external_id", "?"), exc)
        return {**_FALLBACK, "reasoning": f"skipped: LLM error ({exc})"}
