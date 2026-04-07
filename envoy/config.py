"""
Configuration loader and validator.

Non-secret runtime settings are stored in config.yaml. Secrets (API keys, OAuth tokens,
email credentials) belong in the credentials store — see envoy/credentials/store.py.

Usage:
    from envoy.config import load_config
    cfg = load_config("config.yaml")
    print(cfg.candidate.roles)
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, Field


class CandidateConfig(BaseModel):
    roles: list[str] = Field(default_factory=list, description="Target job titles to search for")
    locations: list[str] = Field(default_factory=list, description="Preferred locations")
    remote_ok: bool = True
    skills: list[str] = Field(default_factory=list, description="Candidate skill tags for LLM tailoring context")
    role_types: list[str] = Field(
        default_factory=list,
        description="Accepted role types: permanent, contract, contract_to_hire. Empty = no filter.",
    )


class LimitsConfig(BaseModel):
    max_applications_per_day: Annotated[int, Field(ge=0, le=500)] = 20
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


class SmartRecruitersConfig(BaseModel):
    search_terms: list[str] = Field(default_factory=list)
    location: str = ""
    results_wanted: int = Field(default=100, ge=1)


class CareerJunctionConfig(BaseModel):
    search_terms: list[str] = Field(default_factory=list)
    location: str = ""
    results_wanted: int = Field(default=100, ge=1)


class PNetConfig(BaseModel):
    search_terms: list[str] = Field(default_factory=list)
    location: str = "South Africa"
    results_wanted: int = Field(default=50, ge=1)
    hours_old: int = Field(default=72, ge=1)


class ExecutivePlacementsConfig(BaseModel):
    search_terms: list[str] = Field(default_factory=list)
    location: str = ""       # e.g. "Cape Town"; empty = no location filter
    max_pages: int = Field(default=5, ge=1)  # 10 results/page → 50 jobs per term


class EmergeConfig(BaseModel):
    categories: list[str] = Field(
        default_factory=lambda: [
            "java-jobs",
            "cloud-jobs",
            "c-net-jobs",
            "data-jobs",
            "web-mobile-jobs",
            "devops-jobs",
            "security-jobs",
        ]
    )
    max_pages: int = Field(default=10, ge=1)  # ~12 listings/page → 120 per category


class HireResolveConfig(BaseModel):
    search_terms: list[str] = Field(default_factory=list)  # falls back to candidate.roles
    max_jobs: int = Field(default=100, ge=1)


class DiscoverySourcesConfig(BaseModel):
    """Enabled/disabled flags for each discovery source.

    Field names are the canonical source identifiers and must match the
    ``name`` class attribute of the corresponding adapter class exactly.
    """

    remotive: bool = True
    hn_who_is_hiring: bool = True
    greenhouse: bool = True
    lever: bool = True
    jobspy: bool = True
    indeed: bool = False
    mock_board: bool = False  # safe local testing — never enable in production
    smartrecruiters: bool = False
    careerjunction: bool = False
    pnet: bool = False
    executive_placements: bool = False
    emerge: bool = False
    hire_resolve: bool = False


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
    max_workers: int = Field(default=4, ge=1, le=16)
    jobspy: JobSpyConfig = Field(default_factory=JobSpyConfig)
    smartrecruiters: SmartRecruitersConfig = Field(default_factory=SmartRecruitersConfig)
    careerjunction: CareerJunctionConfig = Field(default_factory=CareerJunctionConfig)
    pnet: PNetConfig = Field(default_factory=PNetConfig)
    ip_rotation: IPRotationConfig = Field(default_factory=IPRotationConfig)
    mock_board: MockBoardConfig = Field(default_factory=MockBoardConfig)
    executive_placements: ExecutivePlacementsConfig = Field(default_factory=ExecutivePlacementsConfig)
    emerge: EmergeConfig = Field(default_factory=EmergeConfig)
    hire_resolve: HireResolveConfig = Field(default_factory=HireResolveConfig)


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
    # Company-level signal weights. Re-normalised over contributing signals — need not sum to 1.0.
    stability:    float = 0.35
    culture:      float = 0.35
    compensation: float = 0.20
    funding:      float = 0.10
    # Job-level signal weights. Re-normalised over contributing signals — need not sum to 1.0.
    salary:       float = 0.40
    recency:      float = 0.35
    remote:       float = 0.25
    role_fit:     float = 0.30
    # Contract-only signal weights (used by ContractScorer; ignored by JobScorer)
    rate_vs_market:        float = 0.40
    contract_length_score: float = 0.20
    extension_likelihood:  float = 0.20
    ir35_penalty:          float = 0.15
    client_type:           float = 0.05


class ScoringConfig(BaseModel):
    company_job_blend: float = 0.5  # final = blend*company + (1-blend)*job
    weights: ScoringWeightsConfig = Field(default_factory=ScoringWeightsConfig)


class LLMConfig(BaseModel):
    base_url: str = "http://localhost:11434"
    model: str = "qwen2.5"


class BrowserConfig(BaseModel):
    chrome_debug_port: int = 9222
    chrome_user_data_dir: str = "~/.envoy/chrome-profile"
    headless: bool = True


class IndeedConfig(BaseModel):
    captcha_model: str = "gemma3:4b"
    otp_poll_interval_seconds: int = 5
    otp_timeout_seconds: int = 60


class OfferZenConfig(BaseModel):
    enabled: bool = False
    slug: str = ""
    check_interval_hours: Annotated[int, Field(ge=1)] = 12
    candidate_name: str = "Samuel"


class AppConfig(BaseModel):
    candidate: CandidateConfig = Field(default_factory=CandidateConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    polling: PollingConfig = Field(default_factory=PollingConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)
    discovery: DiscoveryConfig = Field(default_factory=DiscoveryConfig)
    enrichment: EnrichmentConfig = Field(default_factory=EnrichmentConfig)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    indeed: IndeedConfig = Field(default_factory=IndeedConfig)
    offerzen: OfferZenConfig = Field(default_factory=OfferZenConfig)


def load_config_from_db(db) -> AppConfig:
    """Reconstruct AppConfig from the settings DB table.

    Reads all dotted-path keys written by DatabaseTracker.seed_settings_from_config
    and builds the nested dict that AppConfig.model_validate() expects.
    Falls back to model defaults for any key not present in the DB.
    """
    flat: dict = db.get_settings()

    def get(key: str, default=None):
        return flat.get(key, default)

    raw = {
        "limits": {
            "max_applications_per_day": get("limits.max_applications_per_day", 20),
            "min_match_score":          get("limits.min_match_score", 0.6),
        },
        "polling": {
            "discovery_interval_seconds": get("polling.discovery_interval_seconds", 3600),
            "email_poll_interval_seconds": get("polling.email_poll_interval_seconds", 300),
        },
        "email": {
            "dedicated_inbox": get("email.dedicated_inbox", ""),
            "forward_to":      get("email.forward_to", ""),
        },
        "scoring": {
            "company_job_blend": get("scoring.company_job_blend", 0.5),
            "weights": {
                "stability":    get("scoring.weights.stability",    0.35),
                "culture":      get("scoring.weights.culture",      0.35),
                "compensation": get("scoring.weights.compensation",  0.20),
                "funding":      get("scoring.weights.funding",      0.10),
                "salary":       get("scoring.weights.salary",       0.40),
                "recency":      get("scoring.weights.recency",      0.35),
                "remote":       get("scoring.weights.remote",       0.25),
                "role_fit":     get("scoring.weights.role_fit",     0.30),
                # Contract-only weights
                "rate_vs_market":        get("scoring.weights.rate_vs_market",        0.40),
                "contract_length_score": get("scoring.weights.contract_length_score", 0.20),
                "extension_likelihood":  get("scoring.weights.extension_likelihood",  0.20),
                "ir35_penalty":          get("scoring.weights.ir35_penalty",          0.15),
                "client_type":           get("scoring.weights.client_type",           0.05),
            },
        },
        "discovery": {
            "company_cache_ttl_days": get("discovery.company_cache_ttl_days", 7),
            "remotive_cache_hours":   get("discovery.remotive_cache_hours", 6),
            "max_workers":            get("discovery.max_workers", 4),
            "sources": {
                "remotive":         get("discovery.sources.remotive", False),
                "hn_who_is_hiring": get("discovery.sources.hn_who_is_hiring", False),
                "greenhouse":       get("discovery.sources.greenhouse", False),
                "lever":            get("discovery.sources.lever", False),
                "jobspy":           get("discovery.sources.jobspy", False),
                "indeed":           get("discovery.sources.indeed", False),
                "mock_board":       get("discovery.sources.mock_board", False),
                "smartrecruiters":  get("discovery.sources.smartrecruiters", False),
                "careerjunction":       get("discovery.sources.careerjunction", False),
                "pnet":                 get("discovery.sources.pnet", False),
                "executive_placements": get("discovery.sources.executive_placements", False),
                "emerge":               get("discovery.sources.emerge", False),
                "hire_resolve":         get("discovery.sources.hire_resolve", False),
            },
            "jobspy": {
                "search_terms":   get("discovery.jobspy.search_terms", []),
                "location":       get("discovery.jobspy.location", ""),
                "results_wanted": get("discovery.jobspy.results_wanted", 50),
                "hours_old":      get("discovery.jobspy.hours_old", 72),
            },
            "smartrecruiters": {
                "search_terms":   get("discovery.smartrecruiters.search_terms", []),
                "location":       get("discovery.smartrecruiters.location", ""),
                "results_wanted": get("discovery.smartrecruiters.results_wanted", 100),
            },
            "careerjunction": {
                "search_terms":   get("discovery.careerjunction.search_terms", []),
                "location":       get("discovery.careerjunction.location", ""),
                "results_wanted": get("discovery.careerjunction.results_wanted", 100),
            },
            "pnet": {
                "search_terms":   get("discovery.pnet.search_terms", []),
                "location":       get("discovery.pnet.location", "South Africa"),
                "results_wanted": get("discovery.pnet.results_wanted", 50),
                "hours_old":      get("discovery.pnet.hours_old", 72),
            },
            "ip_rotation": {
                "enabled":      get("discovery.ip_rotation.enabled", False),
                "command":      get("discovery.ip_rotation.command", ""),
                "wait_seconds": get("discovery.ip_rotation.wait_seconds", 10),
            },
            "mock_board": {
                "base_url":    get("discovery.mock_board.base_url", "http://localhost:8889"),
                "board_token": get("discovery.mock_board.board_token", "mock"),
            },
            "executive_placements": {
                "search_terms": get("discovery.executive_placements.search_terms", []),
                "location":     get("discovery.executive_placements.location", ""),
                "max_pages":    get("discovery.executive_placements.max_pages", 5),
            },
            "emerge": {
                "categories": get("discovery.emerge.categories", [
                    "java-jobs", "cloud-jobs", "c-net-jobs", "data-jobs",
                    "web-mobile-jobs", "devops-jobs", "security-jobs",
                ]),
                "max_pages": get("discovery.emerge.max_pages", 10),
            },
            "hire_resolve": {
                "search_terms": get("discovery.hire_resolve.search_terms", []),
                "max_jobs":     get("discovery.hire_resolve.max_jobs", 100),
            },
        },
        "enrichment": {
            "providers": {
                "layoffs_fyi": get("enrichment.providers.layoffs_fyi", True),
                "levels_fyi":  get("enrichment.providers.levels_fyi", True),
                "glassdoor":   get("enrichment.providers.glassdoor", True),
            },
            "glassdoor": {
                "use_playwright":   get("enrichment.glassdoor.use_playwright", False),
                "timeout_seconds":  get("enrichment.glassdoor.timeout_seconds", 15),
                "max_retries":      get("enrichment.glassdoor.max_retries", 3),
            },
        },
        "llm": {
            "base_url": get("llm.base_url", "http://localhost:11434"),
            "model":    get("llm.model",    "qwen2.5"),
        },
        "browser": {
            "chrome_debug_port":    get("browser.chrome_debug_port", 9222),
            "chrome_user_data_dir": get("browser.chrome_user_data_dir", "~/.envoy/chrome-profile"),
            "headless":             get("browser.headless", True),
        },
        "indeed": {
            "captcha_model":             get("indeed.captcha_model", "gemma3:4b"),
            "otp_poll_interval_seconds": get("indeed.otp_poll_interval_seconds", 5),
            "otp_timeout_seconds":       get("indeed.otp_timeout_seconds", 60),
        },
        "offerzen": {
            "enabled":              get("offerzen.enabled", False),
            "slug":                 get("offerzen.slug", ""),
            "check_interval_hours": get("offerzen.check_interval_hours", 12),
            "candidate_name":       get("offerzen.candidate_name", "Samuel"),
        },
    }
    return AppConfig.model_validate(raw)


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    """Load and validate config from a YAML file."""
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with config_path.open() as f:
        raw = yaml.safe_load(f)

    return AppConfig.model_validate(raw)
