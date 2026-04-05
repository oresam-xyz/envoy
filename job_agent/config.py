"""
Configuration loader and validator.

Non-secret runtime settings are stored in config.yaml. Secrets (API keys, OAuth tokens,
email credentials) belong in the credentials store — see job_agent/credentials/store.py.

Usage:
    from job_agent.config import load_config
    cfg = load_config("config.yaml")
    print(cfg.candidate.roles)
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, Field, field_validator


class CandidateConfig(BaseModel):
    roles: list[str] = Field(..., min_length=1, description="Target job titles to search for")
    locations: list[str] = Field(default_factory=list, description="Preferred locations")
    remote_ok: bool = True
    salary_floor: Annotated[int, Field(ge=0)] = 0


class LimitsConfig(BaseModel):
    max_applications_per_day: Annotated[int, Field(ge=1, le=500)] = 20
    min_match_score: Annotated[float, Field(ge=0.0, le=1.0)] = 0.6


class PollingConfig(BaseModel):
    # Stub values — used by Phase 6 orchestrator
    discovery_interval_seconds: Annotated[int, Field(ge=60)] = 3600
    email_poll_interval_seconds: Annotated[int, Field(ge=60)] = 300


class EmailConfig(BaseModel):
    # Stub values — used by Phase 5 email monitor
    dedicated_inbox: str = ""
    forward_to: str = ""


class JobSpyConfig(BaseModel):
    search_terms: list[str] = Field(default_factory=list)
    location: str = ""
    results_wanted: int = Field(default=50, ge=1)
    hours_old: int = Field(default=72, ge=1)


class DiscoverySourcesConfig(BaseModel):
    """Enabled/disabled flags for each discovery source.

    Field names are the canonical source identifiers and must match the
    ``name`` class attribute of the corresponding adapter class exactly.
    """

    remoteok: bool = True
    remotive: bool = True
    hn_who_is_hiring: bool = True
    greenhouse: bool = True
    lever: bool = True
    jobspy: bool = True
    mock_board: bool = False  # safe local testing — never enable in production


class IPRotationConfig(BaseModel):
    enabled: bool = False
    command: str = ""
    wait_seconds: int = 10


class MockBoardConfig(BaseModel):
    base_url: str = "http://localhost:8889"
    board_token: str = "mock"


class DiscoveryConfig(BaseModel):
    sources: DiscoverySourcesConfig = Field(default_factory=DiscoverySourcesConfig)
    company_cache_ttl_days: int = Field(default=7, ge=1)
    remotive_cache_hours: int = Field(default=6, ge=1)
    jobspy: JobSpyConfig = Field(default_factory=JobSpyConfig)
    ip_rotation: IPRotationConfig = Field(default_factory=IPRotationConfig)
    mock_board: MockBoardConfig = Field(default_factory=MockBoardConfig)


class GlassdoorEnrichmentConfig(BaseModel):
    use_playwright: bool = False
    timeout_seconds: Annotated[int, Field(ge=1)] = 15
    max_retries: Annotated[int, Field(ge=1)] = 3


class EnrichmentProvidersConfig(BaseModel):
    """Per-provider enable/disable flags."""

    layoffs_fyi: bool = True
    levels_fyi: bool = True
    glassdoor: bool = True


class EnrichmentConfig(BaseModel):
    providers: EnrichmentProvidersConfig = Field(default_factory=EnrichmentProvidersConfig)
    glassdoor: GlassdoorEnrichmentConfig = Field(default_factory=GlassdoorEnrichmentConfig)


class ScoringWeightsConfig(BaseModel):
    # Company-level signal weights (must sum to 1.0)
    stability:    float = 0.35
    culture:      float = 0.35
    compensation: float = 0.20
    funding:      float = 0.10
    # Job-level signal weights (must sum to 1.0)
    salary:       float = 0.40
    recency:      float = 0.35
    remote:       float = 0.25


class ScoringConfig(BaseModel):
    company_job_blend: float = 0.5  # final = blend*company + (1-blend)*job
    weights: ScoringWeightsConfig = Field(default_factory=ScoringWeightsConfig)


class AppConfig(BaseModel):
    candidate: CandidateConfig
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    polling: PollingConfig = Field(default_factory=PollingConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)
    discovery: DiscoveryConfig = Field(default_factory=DiscoveryConfig)
    enrichment: EnrichmentConfig = Field(default_factory=EnrichmentConfig)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)

    @field_validator("candidate", mode="before")
    @classmethod
    def candidate_required(cls, v: object) -> object:
        if v is None:
            raise ValueError("candidate section is required")
        return v


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    """Load and validate config from a YAML file."""
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with config_path.open() as f:
        raw = yaml.safe_load(f)

    return AppConfig.model_validate(raw)
