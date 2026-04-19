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

from envoy.llm.client import truncate_to_tokens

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

# Regex for job titles that are clearly non-SWE roles
_NON_SWE_TITLE_RE = re.compile(
    r"\b(QA|quality assurance|test automation|tester|testing engineer|"
    r"HR |human resources|recruiter|recruiting|talent acquisition|"
    r"finance|accounting|accountant|sales engineer|sales representative|"
    r"civil engineer|mechanical engineer|structural engineer|"
    r"tutor|tutoring|tutors|teacher|instructor|data entry|translator|translation|"
    r"video editor|video editing|content writer|copywriter|voice over|voiceover)\b",
    re.IGNORECASE,
)

# Regex matched against title + first 1500 chars of description to catch
# infrastructure/ops roles that have generic titles ("Senior Consultant") but
# whose content clearly signals non-software-dev work.
_NON_SWE_DESC_RE = re.compile(
    r"\b(SAN|NAS|storage array|object storage|hyper.converged|"
    r"NetApp|Pure Storage|PowerMax|Commvault|NetBackup|Veeam|Rubrik|"
    r"storage solution[s]?|backup solution[s]?|storage infrastructure|"
    r"enterprise storage|storage tiering|firewall rule|"
    r"network infrastructure)\b",
    re.IGNORECASE,
)

# Freelancer/gig platforms — use "win probability" rubric instead of interview shortlist.
_FREELANCER_SOURCES = frozenset({"freelancer", "twine", "truelancer", "upwork", "peopleperhour"})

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


def _apply_hard_score_caps(
    fit: float, interview: float, job, candidate
) -> tuple[float, float]:
    """Python-level hard caps applied independently to fit_score and interview_score.

    fit caps: wrong primary language, non-SWE role.
    interview caps: location blockers, platform competition/budget signals.

    Returns (fit, interview) after applying all relevant caps.
    """
    title_and_desc = f"{job.title} {(job.description or '')[:500]}"
    candidate_skills_lower = {s.lower() for s in (candidate.skills or [])}

    # ── FIT caps ────────────────────────────────────────────────────────────

    # Wrong primary language: the job requires a language the candidate doesn't have.
    for pattern, skill_forms in _WRONG_LANG_PATTERNS:
        if pattern.search(title_and_desc):
            if not any(s.lower() in candidate_skills_lower for s in skill_forms):
                if fit > 0.05:
                    logger.debug(
                        "Fit cap (wrong primary language): %.2f → 0.05", fit,
                    )
                    fit = 0.05
                break

    # Non-SWE role: title OR description signals primary work is not software development.
    title_plus_desc_head = f"{job.title or ''} {(job.description or '')[:1500]}"
    if _NON_SWE_TITLE_RE.search(job.title or "") or _NON_SWE_DESC_RE.search(title_plus_desc_head):
        if fit > 0.05:
            logger.debug(
                "Fit cap (non-SWE role, source=%s): %.2f → 0.05",
                getattr(job, "source", "unknown"), fit,
            )
            fit = 0.05

    # ── INTERVIEW caps ───────────────────────────────────────────────────────

    # On-site + wrong city: candidate cannot realistically get to this office.
    # Guard: only apply if the location field looks like an actual place name —
    # some scrapers put salary strings ("R100,000/month") in the location column.
    if not job.remote:
        candidate_locations_lower = {
            loc.lower() for loc in (getattr(candidate, "locations", None) or [])
        }
        job_location = (job.location or "").lower()
        looks_like_place = (
            job_location
            and len(job_location) < 120
            and not re.search(r"\d{4,}", job_location)   # salary figures like "100,000"
            and not re.search(r"per (month|hour|annum|year)", job_location)
        )
        if looks_like_place and not any(loc in job_location for loc in candidate_locations_lower):
            if interview > 0.05:
                logger.debug(
                    "Interview cap (on-site wrong city, location=%r): %.2f → 0.05",
                    job.location, interview,
                )
                interview = 0.05

    # Freelancer.com: budget quality cap + bid-count competition cap applied to interview_score.
    if getattr(job, "source", None) == "freelancer":
        raw = getattr(job, "raw", None) or {}
        bid_count = raw.get("bid_count", 0) or 0
        age_h = raw.get("project_age_hours", 0) or 0
        currency = (job.currency or "USD").upper()
        salary_max = job.salary_max or 0
        salary_min = job.salary_min or 0

        budget_cap = 1.0
        if salary_max > 0 and (job.salary_period or "fixed") == "fixed":
            usd_max = _usd_equiv(salary_max, currency)
            usd_min = _usd_equiv(salary_min, currency) if salary_min else usd_max
            _hard_currencies = {"USD", "EUR", "GBP", "CAD", "AUD", "CHF", "NZD"}
            _developing_currencies = {"INR", "PHP", "BDT", "PKR", "NGN", "EGP", "MXN", "BRL"}
            extreme_micro = usd_max <= 20
            micro = (
                usd_max <= 80
                or (currency in _developing_currencies and usd_max <= 150)
                or (currency in _hard_currencies and usd_min <= 35 and usd_max <= 300)
            )
            if extreme_micro:
                budget_cap = 0.10
                logger.debug("Freelancer extreme micro-budget → interview cap %.2f", budget_cap)
            elif micro:
                budget_cap = 0.20
                logger.debug("Freelancer micro-budget → interview cap %.2f", budget_cap)

        bid_cap = interview
        if bid_count >= 50 and age_h >= 168:
            bid_cap = 0.10
            logger.debug("Freelancer dead project (%d bids, %.0fh) → interview cap %.2f", bid_count, age_h, bid_cap)
        elif bid_count >= 200:
            bid_cap = 0.10
        elif bid_count >= 100:
            bid_cap = 0.15
        elif bid_count >= 50:
            bid_cap = round(max(0.10, interview - 0.20), 2)
        elif bid_count >= 20:
            bid_cap = round(max(0.10, interview - 0.10), 2)

        interview = round(min(budget_cap, bid_cap), 2)

    # Twine: pitch-count competition applied to interview_score.
    # The 25-pitch limit is a hard platform constraint (free accounts literally
    # cannot bid once reached), not just a competitive signal — treat it as a
    # near-disqualifier rather than a soft penalty.
    if getattr(job, "source", None) == "twine":
        raw = getattr(job, "raw", None) or {}
        n = raw.get("num_of_pitches", 0) or 0
        no_limits = raw.get("no_pitch_limits", False)
        if not no_limits:
            if n >= 25:
                interview = 0.10  # Hard floor: job is unbiddable for free accounts
            elif n >= 20:
                interview = round(max(0.10, interview - 0.20), 2)
            elif n >= 10:
                interview = round(max(0.10, interview - 0.10), 2)

    # Truelancer: proposal-count competition applied to interview_score.
    if getattr(job, "source", None) == "truelancer":
        raw = getattr(job, "raw", None) or {}
        n = raw.get("bid_count", 0) or 0
        age_h = raw.get("project_age_hours", 0) or 0
        if n >= 20 and age_h >= 168:
            interview = round(max(0.05, min(interview, 0.10)), 2)
        elif n >= 20:
            interview = round(max(0.10, interview - 0.15), 2)
        elif n >= 10:
            interview = round(max(0.10, interview - 0.10), 2)

    # Upwork: proposal-count competition applied to interview_score.
    if getattr(job, "source", None) == "upwork":
        raw = getattr(job, "raw", None) or {}
        n = raw.get("num_proposals", 0) or 0
        age_h = raw.get("project_age_hours", 0) or 0
        if n >= 50 and age_h >= 168:
            interview = round(max(0.10, min(interview, 0.10)), 2)
        elif n >= 50:
            interview = round(max(0.10, interview - 0.20), 2)
        elif n >= 20:
            interview = round(max(0.10, interview - 0.10), 2)

    return fit, interview

# Skip LLM if the description is shorter than this — nothing useful to read
_MIN_DESCRIPTION_LENGTH = 100

# Characters of description sent to the pre-filter model — just enough for a
# binary relevance decision; keeping this tiny is what makes the local 7B fast.
_PRE_FILTER_DESC_CHARS = 300


def pre_filter_job_llm(job, candidate, llm) -> bool:
    """Fast local pre-filter: is this job at all relevant to the candidate?

    Uses a minimal prompt so the local 7B model can answer reliably.
    Fails open on any error — a false-positive costs one Groq call; a
    false-negative silently drops a qualifying job.

    Returns True  → pass to full scorer
    Returns False → skip (scored at 0.1 with pre-filter note)
    """
    desc = (job.description or "").strip()
    if len(desc) < _MIN_DESCRIPTION_LENGTH:
        return True
    try:
        prompt = (
            f"Job title: {job.title}\n"
            f"Description (excerpt): {desc[:_PRE_FILTER_DESC_CHARS]}\n\n"
            f"Candidate skills: {', '.join(candidate.skills or [])}\n\n"
            "Is this job at least potentially relevant to this candidate? "
            "Answer true if there is any reasonable chance of relevance. "
            "Answer false only if it is clearly irrelevant (completely wrong field, "
            "wrong technology stack with no overlap, or clearly not a software role)."
        )
        schema = {
            "type": "object",
            "properties": {"relevant": {"type": "boolean"}},
            "required": ["relevant"],
        }
        result = llm.complete_structured(prompt=prompt, schema=schema)
        return bool(result.get("relevant", True))
    except Exception as exc:
        logger.debug(
            "pre_filter_job_llm: error for %r — failing open: %s",
            getattr(job, "external_id", "?"), exc,
        )
        return True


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
            "role_type":           "contract",
            "day_rate":            None,
            "contract_length":     None,
            "inside_ir35":         None,
            "domain":              "Software Engineering",
            "fit_score":           1.0,
            "interview_score":     1.0,
            "score":               1.0,
            "reasoning":           "fiverr_alert: pre-scored 1.0 (verified client inquiry)",
            "fit_reasoning":       "fiverr_alert: verified client inquiry",
            "interview_reasoning": "fiverr_alert: pre-scored 1.0 (verified client inquiry)",
            "skills":              [],
        }

    _FALLBACK = {
        "role_type":           "unknown",
        "day_rate":            None,
        "contract_length":     None,
        "inside_ir35":         None,
        "domain":              None,
        "fit_score":           0.5,
        "interview_score":     0.5,
        "score":               0.5,
        "reasoning":           "",
        "fit_reasoning":       "",
        "interview_reasoning": "",
        "skills":              [],
        "_transient_error":    False,  # True → caller should not persist scored_at
    }

    if not (candidate.skills or candidate.roles or getattr(candidate, "role_description", None)):
        return {**_FALLBACK, "reasoning": "skipped: candidate profile not configured"}

    desc = (job.description or "").strip()
    if len(desc) < _MIN_DESCRIPTION_LENGTH:
        return {**_FALLBACK, "reasoning": "skipped: description too short"}

    desc_trimmed = truncate_to_tokens(desc)[:_DESCRIPTION_CHAR_LIMIT]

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

    # Upwork competition signals (proposal count + project age, stored in job.raw)
    upwork_competition_block = ""
    if getattr(job, "source", None) == "upwork":
        raw = getattr(job, "raw", None) or {}
        up_parts: list[str] = []
        n = raw.get("num_proposals")
        age_h = raw.get("project_age_hours")
        if n is not None:
            label = "saturated" if n >= 50 else ("competitive" if n >= 20 else "low competition")
            up_parts.append(f"Proposals submitted: {n} ({label})")
        if age_h is not None:
            age_label = f"{age_h:.0f}h" if age_h < 72 else f"{age_h / 24:.1f} days"
            up_parts.append(f"Project age: {age_label}")
        if up_parts:
            upwork_competition_block = (
                "\nUPWORK COMPETITION DATA:\n"
                + "\n".join(f"  - {p}" for p in up_parts)
            )

    salary_str = "not specified"
    if job.salary_min is not None or job.salary_max is not None:
        lo = job.salary_min or job.salary_max
        hi = job.salary_max or job.salary_min
        currency = job.currency or ""
        salary_str = f"{lo}–{hi} {currency}".strip()

    is_freelancer = getattr(job, "source", None) in _FREELANCER_SOURCES

    candidate_locations = getattr(candidate, "locations", None) or []
    remote_ok = getattr(candidate, "remote_ok", True)
    location_line = (
        f"  - Locations: {', '.join(candidate_locations)} | Remote ok: {remote_ok}"
        if candidate_locations else
        f"  - Remote ok: {remote_ok}"
    )

    task2_block = (
        "═══ TASK 2 — WIN PROBABILITY ═══\n"
        "Score 0.0–1.0: if this candidate submits a bid/proposal, what is the probability the client awards them the project?\n"
        "Assess INDEPENDENTLY from fit. A strong fit candidate can still lose a bid.\n\n"
        "Hard blockers (output 0.05 immediately):\n"
        "  • Budget is unrealistically low for the stated scope\n"
        "  • Scope is incoherent or so vague a serious proposal cannot be crafted\n"
        "  • Work is not software development (design-only, manual labour, etc.)\n\n"
        "Rubric:\n"
        "  0.90  Clear scope, realistic budget, skills match is unambiguous\n"
        "  0.75  Good scope and budget, solid match, moderate competition expected\n"
        "  0.60  Reasonable project but some uncertainty (vague requirements or partial skills match)\n"
        "  0.40  Budget tension or unclear scope, or skills only partly match the brief\n"
        "  0.20  Significant mismatch between brief and candidate specialisation\n"
        "  0.05  Hard blocker (see above)\n\n"
        "Reduce for:\n"
        "  • Vague or shifting requirements — client may award cheapest, not best fit\n"
        "  • Budget far below market for the stated scope\n"
        "  • Partial skills match — candidate can do some but not all required tasks\n"
        "Increase for:\n"
        "  • Rare/niche skill explicitly required that candidate has\n"
        "  • Scope is precise and directly matches candidate's demonstrated expertise\n"
        "Round to nearest 0.05.\n\n"
        "NOTE: Competition saturation (bid/proposal count) is handled separately — do not factor it in.\n"
    ) if is_freelancer else (
        "═══ TASK 2 — INTERVIEW SCORE ═══\n"
        "Score 0.0–1.0: if this candidate applied, what is the probability of a shortlist call?\n"
        "Assess INDEPENDENTLY from fit. A strong fit candidate can still have low interview probability.\n\n"
        "Hard blockers (output 0.05 immediately):\n"
        "  • Role is on-site only AND the job city is not in the candidate's listed locations\n"
        "  • Role is not what the title claims (description reveals QA, storage ops, non-dev work)\n\n"
        "Rubric:\n"
        "  0.95  Exceptional match — rare/specific skills explicitly called out, right level, no blockers\n"
        "  0.85  Strong candidate — skills match well, right level, no meaningful blockers\n"
        "  0.70  Good shot — solid match, one uncertainty but nothing fatal\n"
        "  0.50  Competitive — decent fit but real screening risk\n"
        "  0.30  Long shot — significant blocker present\n"
        "  0.05  Hard blocker (see above)\n\n"
        "Reduce within bands for:\n"
        f"  • Title is Senior/Principal/Staff/Lead AND candidate has ≤5 YoE → significant reduction\n"
        "  • Listing via a recruitment agency, not direct employer → small reduction\n"
        "  • Stated salary below candidate floor → large reduction (they won't call)\n"
        "  • Key skills confirmed absent from candidate list → reduction per missing skill\n"
        "  • Timezone constraint that makes the remote arrangement impractical → moderate reduction\n"
        "Increase within bands for:\n"
        "  • Candidate has a rare/specific skill explicitly called out in the JD → small boost\n"
        "Round to nearest 0.05.\n\n"
    )

    prompt = (
        "Analyse this job listing for a candidate. Return a JSON object with two independent scores.\n\n"
        "CANDIDATE:\n"
        f"  - Target roles: {', '.join(candidate.roles or [])}\n"
        f"  - Skills: {', '.join(candidate.skills or [])}\n"
        f"  - Experience: {candidate.years_of_experience} years\n"
        f"  - Looking for: {(getattr(candidate, 'role_description', None) or '')[:300]}\n"
        f"{location_line}\n"
        f"{company_lines}"
        f"{freelancer_competition_block}"
        f"{twine_competition_block}"
        f"{truelancer_competition_block}"
        f"{upwork_competition_block}\n\n"
        f"JOB: {job.title} at {job.company_name}\n"
        f"Location: {job.location or 'unspecified'} | Remote: {job.remote}\n"
        f"Salary: {salary_str}\n\n"
        "DESCRIPTION:\n"
        f"{desc_trimmed}\n\n"
        "═══ TASK 1 — FIT SCORE ═══\n"
        "Score 0.0–1.0: can this candidate do this job?\n"
        "Judge ONLY on skills, domain, and seniority. Ignore location, salary, and hiring probability.\n"
        "IMPORTANT: before identifying any skill as a gap, verify it is absent from the candidate's "
        "skills list above. Do not guess or infer absence — only call something a gap if it is "
        "clearly not in the list.\n\n"
        "Hard ceilings (output this value immediately, skip the rubric):\n"
        "  • Role is NOT primarily software development — QA/testing, HR, finance, sales,\n"
        "    storage/backup infrastructure, civil/mechanical engineering → 0.05\n"
        "  • Job requires a primary coding language entirely absent from candidate skills\n"
        "    (C#/.NET, PHP, Ruby, Swift, COBOL as the MAIN language, not incidental) → 0.05\n\n"
        "Rubric (if no ceiling):\n"
        "  1.00  Perfect match — every required skill present, domain and seniority exact\n"
        "  0.90  Near-perfect — all core requirements met, one trivial gap or minor preference mismatch\n"
        "  0.75  Strong overlap, 1–2 minor gaps, right seniority level\n"
        "  0.60  Good overlap but real gaps (missing key frameworks/tools) or seniority off by 1 level\n"
        "  0.40  Partial overlap — wrong specialisation (e.g. data engineer vs backend) or multiple gaps\n"
        "  0.20  Significant mismatch — mostly wrong stack or wrong engineering discipline\n"
        "Round to nearest 0.05.\n\n"
        f"{task2_block}"
        "═══ REMAINING TASKS ═══\n"
        "ROLE TYPE: use 'permanent' unless the description explicitly mentions contract, freelance, "
        "day rate, outside IR35, B2B, fixed term, or a specific engagement length. "
        "'contract_to_hire' only if the listing says temp-to-perm or contract with view to hire. "
        "'unknown' only for listings that genuinely cannot be classified after reading the full text.\n\n"
        "CONTRACT FIELDS (only if contract/freelance): "
        "day_rate as integer no currency symbol (null if not stated), "
        "contract_length e.g. '6 months' (null if not stated), "
        "inside_ir35: true/false/null.\n\n"
        "DOMAIN: classify the role into the most specific domain that fits the job title and description.\n"
        "Use one of these common labels when they apply:\n"
        "  'Software Engineering', 'Data & ML', 'Business Analysis', 'Product Management',\n"
        "  'Design', 'Engineering Management', 'Quality Assurance', 'DevOps / Infrastructure',\n"
        "  'Cybersecurity', 'IT Support', 'Project Management', 'Sales', 'Marketing', 'Finance'.\n"
        "If none fit well, use a short descriptive label of your own (e.g. 'Blockchain', 'Game Development').\n"
        "Never use 'Other' — always pick the most specific label you can.\n\n"
        "SKILLS: up to 15 specific technical skills/tools/technologies explicitly required or strongly "
        "preferred. Short canonical names only. No soft skills."
    )

    schema = {
        "type": "object",
        "properties": {
            "fit_score":            {"type": "number", "minimum": 0.0, "maximum": 1.0},
            "fit_reasoning":        {"type": "string"},
            "interview_score":      {"type": "number", "minimum": 0.0, "maximum": 1.0},
            "interview_reasoning":  {"type": "string"},
            "role_type":            {"type": "string", "enum": ["permanent", "contract", "contract_to_hire", "unknown"]},
            "day_rate":             {"type": ["integer", "null"]},
            "contract_length":      {"type": ["string", "null"]},
            "inside_ir35":          {"type": ["boolean", "null"]},
            "domain":               {"type": "string"},
            "skills":               {"type": "array", "items": {"type": "string"}, "maxItems": 15},
        },
        "required": ["fit_score", "fit_reasoning", "interview_score", "interview_reasoning", "role_type", "domain"],
    }

    try:
        result = llm.complete_structured(prompt=prompt, schema=schema)
        raw_skills = result.get("skills") or []
        skills = [s.strip() for s in raw_skills if isinstance(s, str) and s.strip()][:15]

        llm_fit = max(0.0, min(1.0, float(result.get("fit_score", 0.5))))
        llm_interview = max(0.0, min(1.0, float(result.get("interview_score", 0.5))))

        fit_score, interview_score = _apply_hard_score_caps(llm_fit, llm_interview, job, candidate)

        # Final score blend: configurable interview weight (default 0.7).
        # interview_weight=0.0 → pure skill fit; 1.0 → pure interview probability.
        iw = float(getattr(weights, "interview_weight", 0.7)) if weights else 0.7
        iw = max(0.0, min(1.0, iw))
        final_score = round(fit_score * (1.0 - iw) + interview_score * iw, 2)

        # Phase 11a: inbound signal bump — recruiter found us, not the reverse.
        inbound_note = ""
        if getattr(job, "via_inbound_email", None) or (
            isinstance(job, dict) and job.get("via_inbound_email")
        ):
            final_score = round(min(1.0, final_score + 0.10), 2)
            inbound_note = " [+0.10 inbound signal]"

        # Freelancer/Twine/Truelancer/Upwork are always contract — don't let LLM override.
        inferred_role_type = (
            "contract"
            if getattr(job, "source", None) in ("freelancer", "twine", "truelancer", "upwork")
            else result.get("role_type", "unknown")
        )
        return {
            "role_type":           inferred_role_type,
            "day_rate":            result.get("day_rate"),
            "contract_length":     result.get("contract_length"),
            "inside_ir35":         result.get("inside_ir35"),
            "domain":              result.get("domain"),
            "fit_score":           fit_score,
            "interview_score":     interview_score,
            "score":               final_score,
            "reasoning":           result.get("interview_reasoning", "") + inbound_note,
            "fit_reasoning":       result.get("fit_reasoning", ""),
            "interview_reasoning": result.get("interview_reasoning", ""),
            "skills":              skills,
        }
    except Exception as exc:
        logger.warning("LLM analysis failed for job %r: %s", getattr(job, "external_id", "?"), exc)
        return {**_FALLBACK, "reasoning": f"skipped: LLM error ({exc})", "_transient_error": True}
