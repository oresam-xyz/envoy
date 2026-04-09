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
import re

logger = logging.getLogger("envoy.scoring.llm_fit")

# Languages where scoring wrong (i.e. candidate doesn't have them) must be caught.
# Maps a regex pattern (matched against title+description) to the canonical skill name.
# Only fires when NONE of the canonical forms appear in candidate.skills.
_WRONG_LANG_PATTERNS: list[tuple[re.Pattern, list[str]]] = [
    (re.compile(r"\bC#\b|\.NET|ASP\.Net|ASPX", re.IGNORECASE), ["C#", "C# .NET", ".NET"]),
    (re.compile(r"\bPHP\b", re.IGNORECASE), ["PHP"]),
    (re.compile(r"\bRuby\b|\bRails\b", re.IGNORECASE), ["Ruby", "Rails", "Ruby on Rails"]),
    (re.compile(r"\bSwift\b|\bKotlin\b", re.IGNORECASE), ["Swift", "Kotlin"]),
    (re.compile(r"\bCOBOL\b", re.IGNORECASE), ["COBOL"]),
    (re.compile(r"\bLua\b", re.IGNORECASE), ["Lua"]),
    (re.compile(r"\bScala\b", re.IGNORECASE), ["Scala"]),
]

# Regex for job titles/descriptions that are clearly non-SWE roles
_NON_SWE_TITLE_RE = re.compile(
    r"\b(QA|quality assurance|test automation|tester|testing engineer|"
    r"HR |human resources|recruiter|recruiting|talent acquisition|"
    r"finance|accounting|accountant|sales engineer|sales representative|"
    r"civil engineer|mechanical engineer|structural engineer|"
    r"tutor|tutoring|tutors|teacher|instructor|data entry|translator|translation|"
    r"video editor|video editing|content writer|copywriter|voice over|voiceover)\b",
    re.IGNORECASE,
)

# Approximate USD exchange rates for micro-budget detection (Freelancer.com).
# Used only for hard-cap logic — not displayed to users.
_APPROX_USD_RATE: dict[str, float] = {
    "USD": 1.00, "EUR": 1.10, "GBP": 1.27, "CAD": 0.73, "AUD": 0.65,
    "CHF": 1.11, "SEK": 0.09, "NOK": 0.09, "DKK": 0.14, "SGD": 0.74,
    "HKD": 0.13, "NZD": 0.60, "ZAR": 0.054, "BRL": 0.20, "MXN": 0.05,
    "INR": 0.012, "PHP": 0.017, "BDT": 0.009, "PKR": 0.0036,
    "NGN": 0.00062, "EGP": 0.032, "ARS": 0.0010,
}


def _usd_equiv(amount: float, currency: str) -> float:
    """Return the approximate USD equivalent of *amount* in *currency*."""
    return amount * _APPROX_USD_RATE.get(currency.upper(), 1.0)


def _apply_hard_score_caps(score: float, job, candidate) -> float:
    """Python-level hard caps as a safety net for clear-cut wrong-fit cases.

    Applied AFTER the LLM score to catch cases where the LLM ignores ceiling rules.
    Only fires on high-confidence signals to avoid false positives.
    """
    title_and_desc = f"{job.title} {(job.description or '')[:500]}"
    candidate_skills_lower = {s.lower() for s in (candidate.skills or [])}

    # Wrong primary language cap: if the job clearly requires a language
    # the candidate doesn't have, score must not exceed 0.30.
    for pattern, skill_forms in _WRONG_LANG_PATTERNS:
        if pattern.search(title_and_desc):
            if not any(s.lower() in candidate_skills_lower for s in skill_forms):
                if score > 0.30:
                    logger.debug(
                        "Hard cap applied (wrong primary language pattern matched): %.2f → 0.30",
                        score,
                    )
                    return 0.30

    # Non-SWE role cap: if title clearly signals a non-software-dev role.
    # Only apply to the title (not the full description) to avoid false positives
    # from job descriptions mentioning QA processes as part of an SWE role.
    # Freelancer marketplace listings use a lower cap (0.15) — on a gig platform,
    # a non-SWE listing is simply the wrong category, not an adjacent role.
    if _NON_SWE_TITLE_RE.search(job.title or ""):
        non_swe_cap = 0.15 if getattr(job, "source", None) == "freelancer" else 0.30
        if score > non_swe_cap:
            logger.debug(
                "Hard cap applied (non-SWE title, source=%s): %.2f → %.2f",
                getattr(job, "source", "unknown"), score, non_swe_cap,
            )
            return non_swe_cap

    # Freelancer.com: deterministic competition + budget quality caps applied after LLM fit.
    # Budget cap and bid cap are computed independently; final = min(both).
    # This prevents the sequential application of both discounts from being too harsh.
    if getattr(job, "source", None) == "freelancer":
        raw = getattr(job, "raw", None) or {}
        bid_count = raw.get("bid_count", 0) or 0
        age_h = raw.get("project_age_hours", 0) or 0
        currency = (job.currency or "USD").upper()
        salary_max = job.salary_max or 0
        salary_min = job.salary_min or 0

        # ── Budget quality cap (fixed-price projects only) ──────────────────
        budget_cap = 1.0  # default: no cap
        if salary_max > 0 and (job.salary_period or "fixed") == "fixed":
            usd_max = _usd_equiv(salary_max, currency)
            usd_min = _usd_equiv(salary_min, currency) if salary_min else usd_max

            # Extreme micro-budget (< ~$20 USD equiv): not viable for any dev work
            extreme_micro = usd_max <= 20

            # Standard micro-budget signals:
            #   a) Absolute threshold: < ~$80 USD equivalent
            #   b) Developing-market currency with max ≤ $150 USD (INR, PHP, etc.)
            #      — these attract fierce local competition at $2/hr rates
            #   c) Hard-currency junk wide-range: min ≤ $35 AND max ≤ $300
            #      (e.g. USD $30–250 for "Lead ML Engineer" — client will accept
            #       any bid, including the lowest; signals unrealistic expectations)
            _hard_currencies = {"USD", "EUR", "GBP", "CAD", "AUD", "CHF", "NZD"}
            _developing_currencies = {"INR", "PHP", "BDT", "PKR", "NGN", "EGP", "MXN", "BRL"}
            micro = (
                usd_max <= 80
                or (currency in _developing_currencies and usd_max <= 150)
                or (currency in _hard_currencies and usd_min <= 35 and usd_max <= 300)
            )

            if extreme_micro:
                budget_cap = 0.15
                logger.debug(
                    "Freelancer extreme micro-budget (%.0f %s ≈ $%.0f): %.2f → %.2f",
                    salary_max, currency, usd_max, score, budget_cap,
                )
            elif micro:
                budget_cap = 0.25
                logger.debug(
                    "Freelancer micro-budget (%.0f %s ≈ $%.0f): %.2f → %.2f",
                    salary_max, currency, usd_max, score, budget_cap,
                )

        # ── Bid-count competition cap ────────────────────────────────────────
        # Applied independently from budget cap; final = min(budget_cap, bid_cap).
        bid_cap = score  # default: no cap

        if bid_count >= 50 and age_h >= 168:
            # Dead project: saturated AND stale — essentially impossible to win
            bid_cap = 0.20
            logger.debug(
                "Freelancer dead project (%d bids, %.0fh): capping at %.2f",
                bid_count, age_h, bid_cap,
            )
        elif bid_count >= 200:
            bid_cap = 0.20
            logger.debug("Freelancer extremely saturated (%d bids): capping at %.2f", bid_count, bid_cap)
        elif bid_count >= 100:
            bid_cap = 0.25
            logger.debug("Freelancer very saturated (%d bids): capping at %.2f", bid_count, bid_cap)
        elif bid_count >= 50:
            bid_cap = round(max(0.10, score - 0.20), 2)
            logger.debug("Freelancer saturated (%d bids): discount → %.2f", bid_count, bid_cap)
        elif bid_count >= 20:
            bid_cap = round(max(0.10, score - 0.10), 2)
            logger.debug("Freelancer competitive (%d bids): discount → %.2f", bid_count, bid_cap)

        final = round(min(budget_cap, bid_cap), 2)
        if final < score:
            return final

    # Twine: deterministic competition discount from pitch count.
    if getattr(job, "source", None) == "twine":
        raw = getattr(job, "raw", None) or {}
        n = raw.get("num_of_pitches", 0) or 0

        # Saturated (≥25 pitches): deduct 0.20 — at this level the listing is
        # gated for free accounts anyway; only kept if no_pitch_limits=True
        if n >= 25:
            discounted = round(max(0.10, score - 0.20), 2)
            if discounted < score:
                logger.debug(
                    "Twine saturation discount (%d pitches): %.2f → %.2f",
                    n, score, discounted,
                )
                return discounted

        # Competitive (10–24 pitches): deduct 0.10
        if n >= 10:
            discounted = round(max(0.10, score - 0.10), 2)
            if discounted < score:
                logger.debug(
                    "Twine competition discount (%d pitches): %.2f → %.2f",
                    n, score, discounted,
                )
                return discounted

    # Truelancer: deterministic competition discount from proposal count.
    if getattr(job, "source", None) == "truelancer":
        raw = getattr(job, "raw", None) or {}
        n = raw.get("bid_count", 0) or 0
        age_h = raw.get("project_age_hours", 0) or 0

        # Dead project (≥20 proposals AND ≥7 days old): hard cap at 0.20
        if n >= 20 and age_h >= 168:
            capped = round(max(0.10, min(score, 0.20)), 2)
            if capped < score:
                logger.debug(
                    "Truelancer dead project (%d proposals, %.0fh): capping at %.2f",
                    n, age_h, capped,
                )
                return capped

        # Saturated (≥20 proposals): deduct 0.15
        if n >= 20:
            discounted = round(max(0.10, score - 0.15), 2)
            if discounted < score:
                logger.debug(
                    "Truelancer saturation discount (%d proposals): %.2f → %.2f",
                    n, score, discounted,
                )
                return discounted

        # Competitive (10–19 proposals): deduct 0.10
        if n >= 10:
            discounted = round(max(0.10, score - 0.10), 2)
            if discounted < score:
                logger.debug(
                    "Truelancer competition discount (%d proposals): %.2f → %.2f",
                    n, score, discounted,
                )
                return discounted

    return score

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
    # Fiverr inquiries that passed the spam filter always score 1.0 —
    # any real client message is worth attending to immediately.
    if getattr(job, "source", None) == "fiverr_alert":
        return {
            "role_type": "contract",
            "day_rate": None,
            "contract_length": None,
            "inside_ir35": None,
            "score": 1.0,
            "reasoning": "fiverr_alert: pre-scored 1.0 (verified client inquiry)",
            "skills": [],
        }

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

    # Freelancer.com competition signals (project-level, stored in job.raw)
    freelancer_competition_block = ""
    if getattr(job, "source", None) == "freelancer":
        raw = getattr(job, "raw", None) or {}
        comp_parts: list[str] = []
        bid_count = raw.get("bid_count")
        age_h = raw.get("project_age_hours")
        recommended_bid = raw.get("recommended_bid")
        if bid_count is not None:
            saturation = "saturated" if bid_count >= 50 else ("competitive" if bid_count >= 20 else "low competition")
            comp_parts.append(f"Total bids: {bid_count} ({saturation})")
        if age_h is not None:
            age_label = f"{age_h:.0f}h" if age_h < 72 else f"{age_h / 24:.1f} days"
            comp_parts.append(f"Project age: {age_label}")
        if recommended_bid is not None:
            comp_parts.append(f"Avg bid amount: {recommended_bid:.0f} {getattr(job, 'currency', '')}")
        if comp_parts:
            freelancer_competition_block = (
                "\nFREELANCER COMPETITION DATA:\n"
                + "\n".join(f"  - {c}" for c in comp_parts)
            )

    # Twine competition signals (per-listing pitch count, stored in job.raw)
    twine_competition_block = ""
    if getattr(job, "source", None) == "twine":
        raw = getattr(job, "raw", None) or {}
        twine_parts: list[str] = []
        n = raw.get("num_of_pitches")
        if n is not None:
            label = "saturated" if n >= 25 else ("competitive" if n >= 10 else "low competition")
            twine_parts.append(f"Pitches received: {n} ({label})")
        if raw.get("no_pitch_limits"):
            twine_parts.append("Pitch limits: none (unlimited applicants)")
        if raw.get("featured"):
            twine_parts.append("Featured/boosted listing")
        if twine_parts:
            twine_competition_block = (
                "\nTWINE COMPETITION DATA:\n"
                + "\n".join(f"  - {p}" for p in twine_parts)
            )

    # Truelancer competition signals (proposal count + project age, stored in job.raw)
    truelancer_competition_block = ""
    if getattr(job, "source", None) == "truelancer":
        raw = getattr(job, "raw", None) or {}
        tl_parts: list[str] = []
        bid_count = raw.get("bid_count")
        age_h = raw.get("project_age_hours")
        if bid_count is not None:
            label = "saturated" if bid_count >= 20 else ("competitive" if bid_count >= 10 else "low competition")
            tl_parts.append(f"Total proposals: {bid_count} ({label})")
        if age_h is not None:
            age_label = f"{age_h:.0f}h" if age_h < 72 else f"{age_h / 24:.1f} days"
            tl_parts.append(f"Project age: {age_label}")
        if tl_parts:
            truelancer_competition_block = (
                "\nTRUELANCER COMPETITION DATA:\n"
                + "\n".join(f"  - {p}" for p in tl_parts)
            )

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
        f"{company_lines}"
        f"{freelancer_competition_block}"
        f"{twine_competition_block}"
        f"{truelancer_competition_block}\n\n"
        f"JOB: {job.title} at {job.company_name}\n"
        f"Location: {job.location or 'unspecified'} | Remote: {job.remote}\n"
        f"Salary: {salary_str}\n\n"
        "DESCRIPTION:\n"
        f"{desc_trimmed}\n\n"
        "Tasks:\n"
        "1. SCORE the candidate fit 0.0–1.0. Work through A then B:\n\n"
        "  A. HARD CEILINGS — check these first. If any applies, score MUST be at or below the ceiling.\n"
        "     Do not compute a base score if a ceiling applies; just output the ceiling value.\n"
        "     • Role is QA/testing/test-automation, civil/mech engineering, finance, HR,\n"
        "       recruiting, or sales (software dev is NOT the primary daily output) → ceiling 0.25\n"
        "     • The job requires the candidate to write code in a primary language that is\n"
        "       absent from the candidate skills list — AND no primary required language is present.\n"
        "       (Example: job requires C#/.NET, PHP, Ruby, or Swift as main language;\n"
        "        candidate has none of those — score = 0.25, not higher.)\n"
        "     • Role is on-site only AND on-site city is NOT in candidate's listed locations → ceiling 0.40\n\n"
        "  B. BASE + PENALTIES (only if no ceiling from A applies):\n"
        "     Pick the best BASE from:\n"
        "       0.85  Title matches candidate target roles + stack fully overlaps + seniority within 1 level\n"
        "       0.70  Right engineering domain, stack mostly overlaps, minor gaps\n"
        "       0.55  Right domain, but stack is adjacent or secondary\n"
        "     Subtract PENALTIES:\n"
        "       −0.15 if title is Staff/Principal/Lead/Architect AND candidate has ≤5 YoE\n"
        "       −0.10 if role has timezone/location constraint incompatible with remote candidate\n"
        f"       −0.10 if role explicitly requires >{candidate.years_of_experience + 2} years experience\n"
        "       −0.10 per key skill confirmed absent from the candidate skills list (verify before applying)\n"
        "     score = base − penalties (floor 0.10). Round to nearest 0.05.\n\n"
        "2. REASONING: one sentence — ceiling letter (if any) or base tier used, and primary factor.\n"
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
        llm_score = max(0.0, min(1.0, float(result.get("score", 0.5))))
        final_score = _apply_hard_score_caps(llm_score, job, candidate)
        # Freelancer and Twine projects are always contract by definition — don't let
        # the LLM classify them as permanent because the description doesn't say "contract"
        inferred_role_type = (
            "contract"
            if getattr(job, "source", None) in ("freelancer", "twine", "truelancer")
            else result.get("role_type", "unknown")
        )
        return {
            "role_type":       inferred_role_type,
            "day_rate":        result.get("day_rate"),
            "contract_length": result.get("contract_length"),
            "inside_ir35":     result.get("inside_ir35"),
            "score":           final_score,
            "reasoning":       result.get("reasoning", ""),
            "skills":          skills,
        }
    except Exception as exc:
        logger.warning("LLM analysis failed for job %r: %s", getattr(job, "external_id", "?"), exc)
        return {**_FALLBACK, "reasoning": f"skipped: LLM error ({exc})"}
