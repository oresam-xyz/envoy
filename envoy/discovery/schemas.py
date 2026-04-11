"""
Standard schemas for the discovery pipeline.

All discovery adapters must normalise their source data to the Job model before
returning results. Company is a first-class entity persisted independently of
job listings and enriched progressively by Phase 2.2 enrichers.
"""

from __future__ import annotations

from datetime import date, datetime, timezone
from enum import Enum

from pydantic import BaseModel, ConfigDict, Field


class Job(BaseModel):
    """Normalised job listing returned by every discovery adapter."""

    model_config = ConfigDict(extra="forbid")

    external_id: str
    source: str
    title: str
    company_name: str
    company_domain: str | None = None
    location: str | None = None
    remote: bool = False
    salary_min: int | None = None
    salary_max: int | None = None
    currency: str | None = None
    salary_period: str | None = None   # "hourly" | "daily" | "weekly" | "monthly" | "annual" | None
    description: str
    apply_url: str
    url: str
    tags: list[str] = Field(default_factory=list)
    # Contract classification — Phase 2.3f
    role_type: str = "unknown"          # "permanent" | "contract" | "contract_to_hire" | "unknown"
    day_rate: int | None = None         # daily rate in local currency
    contract_length: str | None = None  # e.g. "6 months"
    inside_ir35: bool | None = None     # None = not applicable / unknown
    posted_at: datetime | None = None
    discovered_at: datetime = Field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    raw: dict = Field(default_factory=dict)


class HeadcountTrend(str, Enum):
    GROWING = "growing"
    STABLE = "stable"
    SHRINKING = "shrinking"
    UNKNOWN = "unknown"


class Company(BaseModel):
    """
    First-class company entity, persisted independently of job listings.

    All enrichment fields default to None/False/[]. The last_refreshed field
    is a critical signal: None means enrichment has never run (not the same as
    stale). company_match_score is populated by Phase 2.2 scoring engine.
    """

    model_config = ConfigDict(extra="forbid")

    id: int | None = None
    name: str
    domain: str | None = None
    aliases: list[str] = Field(default_factory=list)
    industry: str | None = None
    size_band: str | None = None
    headquarters: str | None = None
    founded_year: int | None = None
    description: str | None = None

    # Glassdoor
    glassdoor_rating: float | None = None
    glassdoor_ceo_approval: float | None = None
    glassdoor_review_count: int | None = None

    # Blind
    blind_rating: float | None = None
    blind_sentiment_summary: str | None = None

    # Interview signals
    interview_difficulty: str | None = None
    interview_experience: str | None = None

    # Funding / Crunchbase
    funding_stage: str | None = None
    total_raised: int | None = None
    last_funding_date: date | None = None
    investors: list[str] = Field(default_factory=list)
    valuation_estimate: int | None = None

    # Layoffs
    layoff_flag: bool = False
    layoff_date: date | None = None
    layoff_size: int | None = None

    # Headcount
    headcount_trend: HeadcountTrend = HeadcountTrend.UNKNOWN

    # Salary / equity — levels.fyi
    eng_salary_p25: int | None = None
    eng_salary_p50: int | None = None
    eng_salary_p75: int | None = None
    equity_typical: str | None = None
    bonus_typical: str | None = None

    # Recruiter contact
    recruiter_name: str | None = None
    recruiter_email: str | None = None
    recruiter_linkedin: str | None = None

    # Scoring — TODO Phase 2.2: populated by company scoring engine
    company_match_score: float | None = None

    # Blacklist
    blacklisted: bool = False
    blacklist_reason: str | None = None

    # Application history
    previously_applied: bool = False
    previous_application_outcome: str | None = None

    # Meta
    notes: str | None = None
    last_refreshed: datetime | None = None  # None = enrichment has never run
    data_sources: list[str] = Field(default_factory=list)
    raw_json: dict = Field(default_factory=dict)

    # Web search enrichment — Phase 2.2a.2
    # None = provider never ran (don't penalise); [] = ran, no signals found (neutral)
    risk_signals: list[dict] | None = None

    # GitHub monitor
    github_org: str | None = None
    github_org_checked_at: datetime | None = None

    # GitLab monitor
    gitlab_org: str | None = None
    gitlab_org_checked_at: datetime | None = None
