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
    roles: list[str] = []                   # target job titles for discovery filtering
    remote_ok: bool = True
    locations: list[str] = []               # preferred work locations for on-site matching

    # Compensation
    salary_floor: int | None = None         # annual, local currency
    salary_currency: str | None = None      # ISO 4217

    # Professional
    current_company: str | None = None
    current_title: str | None = None      # current or most recent job title
    currently_employed: bool = True       # False = unemployed; prevents learned_answers from overriding
    years_of_experience: int | None = None
    notice_period: str | None = None      # e.g. "2-4 weeks", "1 month", "Available Immediately"
    school: str | None = None             # most recent school / university attended
    degree: str | None = None             # most recent degree obtained, e.g. "Bachelor of Arts"
    linkedin_url: str | None = None
    github_url: str | None = None
    portfolio_url: str | None = None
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
    # Detect whether the page has a clear two-column split by checking if words cluster
    # on both sides of the midpoint with a gap in between.
    mid = page_width / 2
    left_words  = [w for w in words if w["x1"] <= mid + 10]
    right_words = [w for w in words if w["x0"] >= mid - 10]

    # Only use column splitting if there are meaningful words on both sides and the
    # right column starts well past the midpoint (genuine two-column layout).
    right_starts = [w["x0"] for w in right_words]
    if right_words and min(right_starts) > page_width * 0.45:
        # Sort each column top-to-bottom, left-to-right within a line
        def col_text(col_words):
            lines: dict[int, list] = {}
            for w in col_words:
                # Group by rounded y0 (5pt tolerance)
                key = round(w["top"] / 5) * 5
                lines.setdefault(key, []).append(w)
            result = []
            for key in sorted(lines):
                line_words = sorted(lines[key], key=lambda w: w["x0"])
                result.append(" ".join(w["text"] for w in line_words))
            return "\n".join(result)

        left_text  = col_text(left_words)
        right_text = col_text(right_words)
        return left_text + "\n\n" + right_text

    return page.extract_text() or ""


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
        logger.debug("Failed to extract resume text from %s", resolved, exc_info=True)
        return None


def load_profile(db: "DatabaseTracker") -> CandidateProfile | None:
    """Load the candidate profile from the database, or return None if not set."""
    row = db.load_candidate_profile()
    if row is None:
        return None
    profile = CandidateProfile.model_validate(row)
    profile.resume_text = extract_resume_text(profile.resume_path)
    return profile


def save_profile(db: "DatabaseTracker", profile: CandidateProfile) -> None:
    """Persist the candidate profile to the database (upsert, single row)."""
    db.save_candidate_profile(profile.model_dump())
