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
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

if TYPE_CHECKING:
    from job_agent.database.tracker import DatabaseTracker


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

    # Job preferences (used by scorer — replaces ScoringCandidateProfile)
    remote_ok: bool = True
    locations: list[str] = []               # preferred work locations for on-site matching

    # Compensation
    salary_floor: int | None = None         # annual, local currency
    salary_currency: str | None = None      # ISO 4217

    # Professional
    current_company: str | None = None
    years_of_experience: int | None = None
    linkedin_url: str | None = None
    github_url: str | None = None
    portfolio_url: str | None = None
    resume_path: str | None = None          # absolute path to PDF

    # Sourcing
    referral_source: str | None = None      # default answer for "how did you hear about us?"

    # EEO / demographic (all optional — candidate chooses what to disclose)
    gender_identity: str | None = None
    ethnicity: list[str] | None = None
    veteran_status: str | None = None
    disability_status: str | None = None


def load_profile(db: "DatabaseTracker") -> CandidateProfile | None:
    """Load the candidate profile from the database, or return None if not set."""
    row = db.load_candidate_profile()
    if row is None:
        return None
    return CandidateProfile.model_validate(row)


def save_profile(db: "DatabaseTracker", profile: CandidateProfile) -> None:
    """Persist the candidate profile to the database (upsert, single row)."""
    db.save_candidate_profile(profile.model_dump())
