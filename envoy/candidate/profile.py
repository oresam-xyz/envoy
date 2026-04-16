"""
Candidate profile model and persistence for Phase 4a.

The profile is persisted as a single JSON row in the candidate_profile table
(enforced by a CHECK constraint: id = 1). Use load_profile() / save_profile()
to read and write it.

The profile doubles as the scoring candidate input (replacing the Phase 2.2b
ScoringCandidateProfile stub). Fields consumed by the scorer:
    salary_floor, salary_currency, remote_ok, locations

The work_authorizations field is the key correctness requirement for the
AnswerResolver: it must list the ISO 3166-1 alpha-2 country codes (or common
names) the candidate is authorised to work in, so the resolver can answer
jurisdiction-specific questions correctly.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict, Field

if TYPE_CHECKING:
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.candidate.profile")

# Directories searched when resume_path is not absolute
_RESUME_SEARCH_DIRS = [
    Path.home() / ".envoy",
    Path.home() / ".envoy" / "resumes",
    Path.home() / "Documents" / "Jobs",
    Path.home() / "Documents",
]


class CandidateProfile(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Identity
    first_name: str
    last_name: str
    preferred_name: str | None = None
    email: str
    phone: str | None = None

    # Location & work auth
    city: str | None = None
    country: str | None = None              # ISO 3166-1 alpha-2, e.g. "ZA"
    work_authorizations: list[str] = []     # ["ZA", "EU", "GB"] — countries authorised to work in
    requires_sponsorship: bool = False

    # Job preferences (used by scorer and discovery filter)
    roles: list[str] = []                   # target job titles — used for discovery search terms and role_fit scoring
    remote_ok: bool = True
    locations: list[str] = []               # preferred work locations for on-site matching
    skills: list[str] = []                  # e.g. ["Python", "BPMN", "Agile"] — LLM tailoring context
    role_types: list[str] = []              # accepted role types; empty = no filter

    # Compensation
    salary_floor: int | None = None         # annual, local currency
    salary_currency: str | None = None      # ISO 4217

    # Contract preferences — Phase 2.2b.2 / 2.3f
    contracting_ok: bool = False
    preferred_day_rate: int | None = None   # daily rate floor, local currency
    day_rate_currency: str | None = None    # ISO 4217, e.g. "ZAR", "GBP"
    ir35_preference: str | None = None      # "outside_only" | "either" | None

    # Professional
    current_company: str | None = None
    current_title: str | None = None      # current or most recent job title
    currently_employed: bool = True       # False = unemployed; resolver returns N/A for current company questions
    years_of_experience: int | None = None
    notice_period: str | None = None      # e.g. "2-4 weeks", "1 month", "Available Immediately"
    school: str | None = None             # most recent school / university attended
    degree: str | None = None             # most recent degree obtained, e.g. "Bachelor of Arts"
    linkedin_url: str | None = None
    github_url: str | None = None
    portfolio_url: str | None = None
    national_id: str | None = None          # SA ID number (required by some local ATS forms)
    resume_path: str | None = None          # absolute or relative path to PDF
    photo_path: str | None = None           # absolute path to headshot image (for PDF render)
    # Extracted resume text — populated at load time, never persisted to DB or API.
    resume_text: str | None = Field(default=None, exclude=True)

    # Language fluency (used by AnswerResolver for "Do you speak X?" questions)
    languages: list[str] = []              # e.g. ["English", "Afrikaans", "Zulu"]

    # EEO / demographic (all optional — candidate chooses what to disclose)
    gender_identity: str | None = None
    ethnicity: list[str] | None = None
    veteran_status: str | None = None
    disability_status: str | None = None

    # Free-text role description — source of truth for job preferences.
    # Derived fields (roles, locations, remote_ok, salary_floor, role_types,
    # ir35_preference, preferred_day_rate) are populated from this by LLM extraction
    # and are no longer user-entered directly.
    role_description: str | None = None


def _resolve_resume_path(resume_path: str) -> Path | None:
    """Return an absolute Path for resume_path, searching common locations."""
    p = Path(resume_path)
    if p.is_absolute():
        return p if p.exists() else None
    for directory in _RESUME_SEARCH_DIRS:
        candidate = directory / p.name
        if candidate.exists():
            return candidate
    return None


def _extract_page_text(page) -> str:
    """Extract text from a pdfplumber page, preserving column order for two-column layouts.

    For pages that have content in two distinct horizontal bands (e.g. a Projects | Education
    split at the bottom), extract each column top-to-bottom separately so words from adjacent
    columns don't interleave. For single-column pages the result is identical to extract_text().
    """
    words = page.extract_words(x_tolerance=3, y_tolerance=3, keep_blank_chars=False)
    if not words:
        return page.extract_text() or ""

    page_width = page.width
    mid = page_width / 2

    # Scan for words that start in or near the right half (within 10px of mid).
    # min(right_starts) tells us where the right column actually begins.
    right_candidates = [w for w in words if w["x0"] >= mid - 10]
    if not right_candidates:
        return page.extract_text() or ""

    actual_split = min(w["x0"] for w in right_candidates)

    # Only use column splitting when the right column genuinely starts at or beyond
    # the page midpoint (≥ 49%).  CVs with a narrow sidebar (e.g. 30/70 split) have
    # right-column content starting at ~30% of page width; splitting at mid=50% cuts
    # those sentences in half and produces garbled output — fall back to extract_text().
    if actual_split < page_width * 0.49:
        return page.extract_text() or ""

    # Genuine ≥50/50 layout.  Use actual_split as the boundary.
    left_words  = [w for w in words if w["x1"] <= actual_split + 10]
    right_words = [w for w in words if w["x0"] >= actual_split - 10]

    def col_text(col_words):
        lines: dict[int, list] = {}
        for w in col_words:
            key = round(w["top"] / 5) * 5
            lines.setdefault(key, []).append(w)
        result = []
        for key in sorted(lines):
            line_words = sorted(lines[key], key=lambda w: w["x0"])
            result.append(" ".join(w["text"] for w in line_words))
        return "\n".join(result)

    return col_text(left_words) + "\n\n" + col_text(right_words)


def extract_resume_text(resume_path: str | None) -> str | None:
    """Extract plain text from a PDF resume. Returns None on any failure."""
    if not resume_path:
        return None
    resolved = _resolve_resume_path(resume_path)
    if resolved is None:
        logger.debug("Resume PDF not found: %s", resume_path)
        return None
    try:
        import pdfplumber
        with pdfplumber.open(resolved) as pdf:
            return "\n".join(_extract_page_text(page) for page in pdf.pages).strip() or None
    except Exception:
        logger.warning("Failed to extract resume text from %s", resolved, exc_info=True)
        return None


def _format_structured_resume(structured: dict) -> str:
    """Convert resume_structured_json into clean prose for LLM context.

    Uses the LLM-extracted structured data rather than raw PDF text, which
    avoids column-interleaving artefacts from two-column PDF layouts.
    """
    lines: list[str] = []

    name = structured.get("name") or ""
    title = structured.get("title") or ""
    if name or title:
        lines.append(f"{name} — {title}".strip(" —"))

    summary = structured.get("summary") or ""
    if summary:
        lines += ["", "SUMMARY:", summary]

    experience = structured.get("experience") or []
    if experience:
        lines += ["", "EXPERIENCE:"]
        for exp in experience:
            company = exp.get("company") or ""
            role = exp.get("role") or ""
            start = exp.get("start") or ""
            end = exp.get("end") or "Present"
            header = f"{company} — {role} ({start} – {end})"
            lines.append(header)
            context = exp.get("context") or ""
            if context:
                lines.append(context)
            for bullet in exp.get("bullets") or []:
                lines.append(f"• {bullet}")

    education = structured.get("education") or []
    if education:
        lines += ["", "EDUCATION:"]
        for edu in education:
            degree = edu.get("degree") or ""
            institution = edu.get("institution") or ""
            year = edu.get("year") or ""
            entry = degree
            if institution:
                entry += f" — {institution}"
            if year:
                entry += f" ({year})"
            if entry.strip():
                lines.append(entry)

    return "\n".join(lines)


def load_profile(db: "DatabaseTracker") -> CandidateProfile | None:
    """Load the candidate profile from the database, or return None if not set.

    Populates resume_text from resume_structured_json if available (clean LLM-extracted
    structure), falling back to raw PDF extraction only when the structured data is absent.
    """
    row = db.load_candidate_profile()
    if row is None:
        return None
    profile = CandidateProfile.model_validate(row)

    structured = db.load_resume_structured()
    if structured:
        profile.resume_text = _format_structured_resume(structured)
        # Populate education fields from structured resume if not already set
        education_list = structured.get("education") or []
        if education_list and not profile.degree:
            top_edu = education_list[0]
            profile.degree = top_edu.get("degree")
            profile.school = top_edu.get("institution")
    else:
        profile.resume_text = extract_resume_text(profile.resume_path)

    return profile


def save_profile(db: "DatabaseTracker", profile: CandidateProfile) -> None:
    """Persist the candidate profile to the database (upsert, single row)."""
    db.save_candidate_profile(profile.model_dump())
