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


class AppConfig(BaseModel):
    candidate: CandidateConfig
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    polling: PollingConfig = Field(default_factory=PollingConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)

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
