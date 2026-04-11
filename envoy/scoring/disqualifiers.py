"""
Hard disqualifier checks — extracted from JobScorer / ContractScorer.

check_disqualifiers() is the single entry point. It runs before any LLM call
so we don't waste tokens on jobs that are definitively unsuitable.
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.candidate.profile import CandidateProfile
    from envoy.discovery.schemas import Company, Job

logger = logging.getLogger("envoy.scoring.disqualifiers")

# Matches salary/rate data that sometimes appears in the location field
_SALARY_LOC_RE = re.compile(
    r"r\s*[\d,.]|per\s+(?:hour|month|annum|day)\b",
    re.IGNORECASE,
)

_UNKNOWN_LOCATIONS = {"undisclosed", "n/a", "na", "unknown", "tbc", "tbd", "various"}

# Minimum description length (chars) before attempting language detection.
# Short descriptions don't have enough signal — skip detection to avoid false positives.
_LANG_DETECT_MIN_CHARS = 150

# Maps langdetect ISO 639-1 codes to common English language names.
# Only needs to cover languages likely to appear in job descriptions.
_LANG_CODE_TO_NAME: dict[str, str] = {
    "af": "Afrikaans",
    "ar": "Arabic",
    "bg": "Bulgarian",
    "bn": "Bengali",
    "ca": "Catalan",
    "cs": "Czech",
    "cy": "Welsh",
    "da": "Danish",
    "de": "German",
    "el": "Greek",
    "en": "English",
    "es": "Spanish",
    "et": "Estonian",
    "fa": "Persian",
    "fi": "Finnish",
    "fr": "French",
    "gu": "Gujarati",
    "he": "Hebrew",
    "hi": "Hindi",
    "hr": "Croatian",
    "hu": "Hungarian",
    "id": "Indonesian",
    "it": "Italian",
    "ja": "Japanese",
    "kn": "Kannada",
    "ko": "Korean",
    "lt": "Lithuanian",
    "lv": "Latvian",
    "mk": "Macedonian",
    "ml": "Malayalam",
    "mr": "Marathi",
    "ms": "Malay",
    "nl": "Dutch",
    "no": "Norwegian",
    "pa": "Punjabi",
    "pl": "Polish",
    "pt": "Portuguese",
    "ro": "Romanian",
    "ru": "Russian",
    "sk": "Slovak",
    "sl": "Slovenian",
    "sq": "Albanian",
    "sr": "Serbian",
    "sv": "Swedish",
    "sw": "Swahili",
    "ta": "Tamil",
    "te": "Telugu",
    "th": "Thai",
    "tl": "Filipino",
    "tr": "Turkish",
    "uk": "Ukrainian",
    "ur": "Urdu",
    "vi": "Vietnamese",
    "zh-cn": "Chinese",
    "zh-tw": "Chinese",
    "zu": "Zulu",
}


def _detect_jd_language(description: str) -> str | None:
    """Return the detected language name (e.g. "French"), or None on failure.

    Uses the first 2000 chars of the description — enough signal, avoids
    unnecessary work on long JDs. Returns None if langdetect is unavailable,
    the description is too short, or detection confidence is low.
    """
    if len(description) < _LANG_DETECT_MIN_CHARS:
        return None
    try:
        from langdetect import DetectorFactory, detect_langs
        # Seed for reproducible results — langdetect is non-deterministic by default
        DetectorFactory.seed = 0
        results = detect_langs(description[:2000])
        if not results:
            return None
        top = results[0]
        # Only act on high-confidence detections to avoid false positives
        if top.prob < 0.90:
            return None
        return _LANG_CODE_TO_NAME.get(top.lang)
    except Exception:
        logger.debug("Language detection failed", exc_info=True)
        return None


def check_disqualifiers(
    job: "Job",
    company: "Company",
    candidate: "CandidateProfile",
    floor_cache: dict,
    location_compat: dict[str, bool] | None = None,
) -> tuple[bool, str | None]:
    """Return (is_disqualified, reason) for a job/company/candidate triple.

    Checks are ordered cheapest-first. Returns on the first match so we never
    do more work than needed.

    Args:
        floor_cache: pre-converted salary floors keyed by currency code (upper).
                     Built by compute_and_store_floor_conversions().
        location_compat: optional LLM-resolved {job_location: compatible} map.
                         If None, location check is skipped for fuzzy cases.
    """
    # 1. Company blacklisted
    if company.blacklisted:
        reason = company.blacklist_reason or "no reason given"
        return True, f"company_blacklisted: {reason}"

    # 2. Previously applied with bad outcome
    if company.previously_applied and company.previous_application_outcome in (
        "rejected", "ghosted"
    ):
        return True, f"previously_applied: {company.previous_application_outcome}"

    # 3. Salary below floor (permanent/recurring roles only — skip one-off project budgets)
    if (
        job.salary_max is not None
        and (candidate.salary_floor or 0) > 0
        and job.salary_period != "fixed"
    ):
        from envoy.scoring.salary_period import to_annual
        floor = _floor_in_currency(
            job.currency, candidate.salary_floor, candidate.salary_currency, floor_cache
        )
        if to_annual(job.salary_max, job.salary_period) < floor:
            return True, "salary_below_floor"

    # 4. Location mismatch (on-site job, candidate has location preferences)
    if not job.remote and candidate.remote_ok and job.location and candidate.locations:
        loc_lower = job.location.lower().strip()
        if (
            not _SALARY_LOC_RE.search(loc_lower)
            and loc_lower not in _UNKNOWN_LOCATIONS
        ):
            if location_compat is not None:
                if not location_compat.get(job.location, True):
                    return True, "location_mismatch"
            # If no compat map provided, skip — LLM scoring will penalise appropriately

    # 5. JD language mismatch — candidate cannot work in the JD's language
    if candidate.languages:
        jd_lang = _detect_jd_language(job.description or "")
        if jd_lang is not None:
            candidate_langs_lower = {lang.lower() for lang in candidate.languages}
            if jd_lang.lower() not in candidate_langs_lower:
                return True, f"jd_language_mismatch: {jd_lang}"

    # 6. IR35 mismatch (contract roles)
    if job.inside_ir35 is True:
        pref = getattr(candidate, "ir35_preference", None)
        if pref == "outside_only":
            return True, "inside_ir35"

    # 7. Day rate below floor (contract roles, 80% threshold)
    if job.day_rate is not None:
        preferred = getattr(candidate, "preferred_day_rate", None) or 0
        if preferred > 0:
            floor_rate = _floor_in_currency(
                job.currency,
                float(preferred),
                getattr(candidate, "day_rate_currency", None),
                floor_cache,
            )
            if job.day_rate < floor_rate * 0.8:
                return True, "rate_below_floor"

    return False, None


def _floor_in_currency(
    job_currency: str | None,
    raw_floor: float,
    candidate_currency: str | None,
    floor_cache: dict,
) -> float:
    """Return the candidate's salary floor converted to the job's currency.

    Uses pre-computed floor_cache where possible; falls back to raw_floor
    when conversion data is unavailable.
    """
    if job_currency:
        cached = floor_cache.get(job_currency.upper())
        if cached is not None:
            return cached
    if not job_currency or not candidate_currency:
        return raw_floor
    if job_currency.upper() == candidate_currency.upper():
        return raw_floor
    return raw_floor  # conversion unavailable — conservative fallback
