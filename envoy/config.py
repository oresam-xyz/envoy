"""
Configuration loader and validator.

Non-secret runtime settings are stored in config.yaml. Secrets (API keys, OAuth tokens,
email credentials) belong in the credentials store — see envoy/credentials/store.py.

Usage:
    from envoy.config import load_config
    cfg = load_config("config.yaml")
    print(cfg.candidate.locations)
"""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import yaml
from pydantic import BaseModel, Field, model_validator


class CandidateConfig(BaseModel):
    locations: list[str] = Field(default_factory=list, description="Preferred locations")
    remote_ok: bool = True
    skills: list[str] = Field(default_factory=list, description="Candidate skill tags for LLM tailoring context")
    role_types: list[str] = Field(
        default_factory=list,
        description="Accepted role types: permanent, contract, contract_to_hire. Empty = no filter.",
    )

    @model_validator(mode="before")
    @classmethod
    def _alias_roles(cls, data: dict) -> dict:
        """Accept legacy 'roles' key from config.yaml as an alias for 'role_types'."""
        if isinstance(data, dict) and "roles" in data and "role_types" not in data:
            data = {**data, "role_types": data.pop("roles")}
        return data
    salary_floor: int | None = None       # annual, in salary_currency
    salary_currency: str | None = None    # ISO 4217, e.g. "ZAR"


class LimitsConfig(BaseModel):
    max_applications_per_day: Annotated[int, Field(ge=0, le=500)] = 20
    min_match_score: Annotated[float, Field(ge=0.0, le=1.0)] = 0.6
    max_per_company: Annotated[int, Field(ge=0, le=50)] = 1
    # 0 = no per-company limit; recruiter sources always exempt
    submission_delay_min_seconds: Annotated[int, Field(ge=0, le=300)] = 45
    submission_delay_max_seconds: Annotated[int, Field(ge=0, le=600)] = 90
    auto_submit_enabled: bool = False
    board_rate_limits: dict[str, float] = Field(
        default_factory=lambda: {
            "pnet": 1.5,
            "careerjunction": 2.0,
            "indeed": 3.0,
            "upwork": 2.0,
            "hire_resolve": 1.0,
            "executive_placements": 1.0,
        }
    )


class PollingConfig(BaseModel):
    # Stub values — used by Phase 6 orchestrator
    discovery_interval_seconds: Annotated[int, Field(ge=60)] = 3600
    email_poll_interval_seconds: Annotated[int, Field(ge=60)] = 300


class EmailConfig(BaseModel):
    # Stub values — used by Phase 5 email monitor
    dedicated_inbox: str = ""
    forward_to: str = ""
    # Alert adapter toggles (Phase 5e) — overridable via dashboard settings
    alert_adapters_careerjunction_alert: bool = True
    alert_adapters_executiveplacements_alert: bool = True
    alert_adapters_fiverr_alert: bool = True
    alert_adapters_freelancer_alert: bool = True
    alert_adapters_twine_alert: bool = True
    alert_adapters_generic_alert: bool = True
    # Classifier settings — overridable via dashboard settings
    classifier_confidence_threshold: float = 0.7
    classifier_llm_fallback: bool = True


class SmartRecruitersConfig(BaseModel):
    location: str = ""
    results_wanted: int = Field(default=100, ge=1)


class CareerJunctionConfig(BaseModel):
    location: str = ""
    results_wanted: int = Field(default=100, ge=1)
    search_terms: list[str] = Field(default_factory=list)


class PNetConfig(BaseModel):
    location: str = "South Africa"
    results_wanted: int = Field(default=50, ge=1)
    hours_old: int = Field(default=72, ge=1)
    search_terms: list[str] = Field(default_factory=list)


class ExecutivePlacementsConfig(BaseModel):
    location: str = ""       # e.g. "Cape Town"; empty = no location filter
    max_pages: int = Field(default=5, ge=1)  # 10 results/page → 50 jobs per term
    search_terms: list[str] = Field(default_factory=list)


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
    max_jobs: int = Field(default=100, ge=1)


class JobspressoConfig(BaseModel):
    max_jobs: int = Field(default=200, ge=1)


class PeoplePerHourConfig(BaseModel):
    max_pages: int = Field(default=3, ge=1)   # pages per category (~20 jobs/page)
    max_jobs: int = Field(default=60, ge=1)   # cap per category


class FreelancerConfig(BaseModel):
    max_pages: int = Field(default=3, ge=1)   # pages per skill ID (~100 projects/page)
    max_jobs: int = Field(default=60, ge=1)   # cap per skill ID


class TwineConfig(BaseModel):
    max_pages: int = Field(default=3, ge=1)   # pages per role slug (~20 listings/page)
    max_jobs: int = Field(default=60, ge=1)   # cap per role slug


class TruelancerConfig(BaseModel):
    max_pages: int = Field(default=3, ge=1)   # pages per skill slug (~15 projects/page)
    max_jobs: int = Field(default=60, ge=1)   # cap per skill slug


class UpworkConfig(BaseModel):
    max_pages: int = Field(default=3, ge=1)   # pages per search term (~50 jobs/page)
    max_jobs: int = Field(default=60, ge=1)   # cap per search term


class IndeedConfig(BaseModel):
    max_pages: int = Field(default=3, ge=1)   # pages per search term (~15 results/page)
    max_jobs: int = Field(default=60, ge=1)   # cap per search term


class HNWhoIsHiringConfig(BaseModel):
    months_back: int = Field(default=1, ge=0, le=6)



class DiscoverySourcesConfig(BaseModel):
    """Enabled/disabled flags for each discovery source.

    Field names are the canonical source identifiers and must match the
    ``name`` class attribute of the corresponding adapter class exactly.
    """

    remotive: bool = True
    hn_who_is_hiring: bool = True
    greenhouse: bool = True
    lever: bool = True
    mock_board: bool = False  # safe local testing — never enable in production
    smartrecruiters: bool = False
    careerjunction: bool = False
    pnet: bool = False
    executive_placements: bool = False
    emerge: bool = False
    hire_resolve: bool = False
    jobspresso: bool = False   # global remote tech board — WP REST API, Level 1
    peopleperhour: bool = False  # PPH freelance marketplace — Level 1 httpx scraping
    freelancer: bool = False     # Freelancer.com marketplace — Level 1 REST API, manual-approve only
    twine: bool = False          # Twine.net freelance marketplace — Level 1 REST API, manual-approve only
    truelancer: bool = False     # Truelancer freelance marketplace — Level 1 public JSON API, manual-approve only
    upwork: bool = False         # Upwork freelance marketplace — Playwright Level 2, manual-approve only
    jobicy: bool = False         # Jobicy remote job board — Level 1 public JSON API
    working_nomads: bool = False  # Working Nomads remote job board — Level 1 public JSON API
    arc_dev: bool = False        # Arc.dev remote developer marketplace — Level 1 httpx, __NEXT_DATA__
    indeed: bool = False         # Indeed ZA — Level 2 Playwright, manual-approve only
    hitmarker: bool = False       # Hitmarker game dev job board — Typesense API, Level 1 httpx


class MockBoardConfig(BaseModel):
    base_url: str = "http://localhost:8889"
    board_token: str = "mock"


class DiscoveryConfig(BaseModel):
    sources: DiscoverySourcesConfig = Field(default_factory=DiscoverySourcesConfig)
    company_cache_ttl_days: int = Field(default=7, ge=1)
    remotive_cache_hours: int = Field(default=6, ge=1)
    max_workers: int = Field(default=4, ge=1, le=16)
    smartrecruiters: SmartRecruitersConfig = Field(default_factory=SmartRecruitersConfig)
    careerjunction: CareerJunctionConfig = Field(default_factory=CareerJunctionConfig)
    pnet: PNetConfig = Field(default_factory=PNetConfig)
    mock_board: MockBoardConfig = Field(default_factory=MockBoardConfig)
    executive_placements: ExecutivePlacementsConfig = Field(default_factory=ExecutivePlacementsConfig)
    emerge: EmergeConfig = Field(default_factory=EmergeConfig)
    hire_resolve: HireResolveConfig = Field(default_factory=HireResolveConfig)
    jobspresso: JobspressoConfig = Field(default_factory=JobspressoConfig)
    hn_who_is_hiring: HNWhoIsHiringConfig = Field(default_factory=HNWhoIsHiringConfig)
    peopleperhour: PeoplePerHourConfig = Field(default_factory=PeoplePerHourConfig)
    freelancer: FreelancerConfig = Field(default_factory=FreelancerConfig)
    twine: TwineConfig = Field(default_factory=TwineConfig)
    truelancer: TruelancerConfig = Field(default_factory=TruelancerConfig)
    upwork: UpworkConfig = Field(default_factory=UpworkConfig)
    indeed: IndeedConfig = Field(default_factory=IndeedConfig)


class EnrichmentProvidersConfig(BaseModel):
    web_search: bool = True    # DuckDuckGo news + LLM signal extraction


class EnrichmentConfig(BaseModel):
    providers: EnrichmentProvidersConfig = Field(default_factory=EnrichmentProvidersConfig)


class ScoringWeightsConfig(BaseModel):
    # Company-level signal weights. Re-normalised over contributing signals — need not sum to 1.0.
    stability:    float = 0.35
    culture:      float = 0.35
    compensation: float = 0.20
    funding:      float = 0.10
    web_signals:  float = 0.20    # DDG news signal aggregate — Phase 2.2a.2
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
    # LLM profile scoring blend: final = fit*(1-w) + interview*w
    # 0.0 = pure skill fit, 1.0 = pure interview probability. Default 0.7.
    interview_weight: float = 0.7


class ScoringConfig(BaseModel):
    company_job_blend: float = 0.5  # final = blend*company + (1-blend)*job
    weights: ScoringWeightsConfig = Field(default_factory=ScoringWeightsConfig)
    score_ttl_days: int = 14  # re-score jobs older than this many days
    source_auto_disable: bool = False  # disable discovery sources whose qualifying rate < 1% once ≥ 90% of their jobs are scored


class BrowserConfig(BaseModel):
    chrome_debug_port: int = 9222
    chrome_user_data_dir: str = "~/.envoy/chrome-profile"
    headless: bool = True


class OfferZenConfig(BaseModel):
    enabled: bool = False
    slug: str = ""
    candidate_name: str = "Samuel"


class GitHubMonitorConfig(BaseModel):
    enabled: bool = False        # off until github_token credential is set
    poll_interval_hours: int = 24
    max_orgs_per_run: int = 200
    org_retry_days: int = 14     # re-attempt org discovery after N days (was 30)
    seed_enabled: bool = True    # seed new company stubs from GitHub repo search
    seed_interval_days: int = 1  # re-seed daily
    seed_max_new_orgs: int = 100  # cap new stubs per seed run
    seed_min_repos: int = 5      # minimum public_repos for an org to qualify


class GitLabMonitorConfig(BaseModel):
    enabled: bool = False
    poll_interval_hours: int = 24
    max_orgs_per_run: int = 200
    org_retry_days: int = 30
    seed_enabled: bool = True    # seed new company stubs from GitLab project search
    seed_interval_days: int = 1  # re-seed daily
    seed_max_new_orgs: int = 100  # cap new stubs per seed run
    seed_min_repos: int = 5      # minimum public projects for a group to qualify


class OutreachConfig(BaseModel):
    enabled: bool = False
    min_signal_confidence: float = 0.75   # MemberEvent (0.75) or skill-match CreateEvent (0.85)
    min_company_score: float = 0.5        # company_match_score gate
    outreach_cooldown_days: int = 90      # skip if outreach job exists within N days
    collaboration_enabled: bool = False   # cold outreach to early-stage GitHub-seeded orgs
    collaboration_min_confidence: float = 0.65  # includes ReleaseEvent/PublicEvent signals


class LLMConfig(BaseModel):
    business_hours_suppress: bool = True   # suppress automated LLM during business hours
    business_hours_start: int = 8          # start of suppression window (hour, SAST, inclusive)
    business_hours_end: int = 18           # end of suppression window (hour, SAST, exclusive)
    business_hours_weekdays_only: bool = True  # only suppress Mon–Fri; always run on weekends


class SchedulingConfig(BaseModel):
    timezone: str = "Africa/Johannesburg"
    slot_duration_minutes: int = 60
    slots_to_offer: int = 3
    working_hours_start: str = "09:00"
    working_hours_end: str = "17:30"
    morning_window_end: str = "12:30"
    afternoon_window_start: str = "14:00"


class AppConfig(BaseModel):
    candidate: CandidateConfig = Field(default_factory=CandidateConfig)
    limits: LimitsConfig = Field(default_factory=LimitsConfig)
    polling: PollingConfig = Field(default_factory=PollingConfig)
    email: EmailConfig = Field(default_factory=EmailConfig)
    discovery: DiscoveryConfig = Field(default_factory=DiscoveryConfig)
    enrichment: EnrichmentConfig = Field(default_factory=EnrichmentConfig)
    scoring: ScoringConfig = Field(default_factory=ScoringConfig)
    browser: BrowserConfig = Field(default_factory=BrowserConfig)
    offerzen: OfferZenConfig = Field(default_factory=OfferZenConfig)
    github_monitor: GitHubMonitorConfig = Field(default_factory=GitHubMonitorConfig)
    gitlab_monitor: GitLabMonitorConfig = Field(default_factory=GitLabMonitorConfig)
    outreach: OutreachConfig = Field(default_factory=OutreachConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    scheduling: SchedulingConfig = Field(default_factory=SchedulingConfig)


def load_config_from_db(db, config_path: str | Path = "config.yaml") -> AppConfig:
    """Load config from yaml, then apply user-tunable DB overrides.

    Board settings, infrastructure config (LLM, browser, enrichment, etc.) always
    come from config.yaml. Only the keys exposed in the dashboard Settings UI are
    stored in and overridden by the DB: scoring weights, limits, and source toggles.
    """
    cfg = load_config(config_path)
    flat: dict = db.get_settings()

    def get(key: str, default=None):
        return flat.get(key, default)

    # Scoring weights
    cfg.scoring.company_job_blend          = get("scoring.company_job_blend",          cfg.scoring.company_job_blend)
    cfg.scoring.weights.stability          = get("scoring.weights.stability",          cfg.scoring.weights.stability)
    cfg.scoring.weights.culture            = get("scoring.weights.culture",            cfg.scoring.weights.culture)
    cfg.scoring.weights.compensation       = get("scoring.weights.compensation",       cfg.scoring.weights.compensation)
    cfg.scoring.weights.funding            = get("scoring.weights.funding",            cfg.scoring.weights.funding)
    cfg.scoring.weights.salary             = get("scoring.weights.salary",             cfg.scoring.weights.salary)
    cfg.scoring.weights.recency            = get("scoring.weights.recency",            cfg.scoring.weights.recency)
    cfg.scoring.weights.remote             = get("scoring.weights.remote",             cfg.scoring.weights.remote)
    cfg.scoring.weights.interview_weight   = get("scoring.weights.interview_weight",   cfg.scoring.weights.interview_weight)

    # Limits
    cfg.limits.max_applications_per_day    = get("limits.max_applications_per_day",    cfg.limits.max_applications_per_day)
    cfg.limits.min_match_score             = get("limits.min_match_score",             cfg.limits.min_match_score)
    cfg.limits.auto_submit_enabled         = get("limits.auto_submit_enabled",         cfg.limits.auto_submit_enabled)
    cfg.limits.max_per_company             = get("limits.max_per_company",             cfg.limits.max_per_company)
    cfg.limits.submission_delay_min_seconds = get("limits.submission_delay_min_seconds", cfg.limits.submission_delay_min_seconds)
    cfg.limits.submission_delay_max_seconds = get("limits.submission_delay_max_seconds", cfg.limits.submission_delay_max_seconds)

    # Source toggles
    s = cfg.discovery.sources
    s.remotive             = get("discovery.sources.remotive",             s.remotive)
    s.hn_who_is_hiring     = get("discovery.sources.hn_who_is_hiring",     s.hn_who_is_hiring)
    s.greenhouse           = get("discovery.sources.greenhouse",           s.greenhouse)
    s.lever                = get("discovery.sources.lever",                s.lever)
    s.mock_board           = get("discovery.sources.mock_board",           s.mock_board)
    s.smartrecruiters      = get("discovery.sources.smartrecruiters",      s.smartrecruiters)
    s.careerjunction       = get("discovery.sources.careerjunction",       s.careerjunction)
    s.pnet                 = get("discovery.sources.pnet",                 s.pnet)
    s.executive_placements = get("discovery.sources.executive_placements", s.executive_placements)
    s.emerge               = get("discovery.sources.emerge",               s.emerge)
    s.hire_resolve         = get("discovery.sources.hire_resolve",         s.hire_resolve)
    s.jobspresso           = get("discovery.sources.jobspresso",           s.jobspresso)
    s.peopleperhour        = get("discovery.sources.peopleperhour",        s.peopleperhour)
    s.freelancer           = get("discovery.sources.freelancer",           s.freelancer)
    s.twine                = get("discovery.sources.twine",                s.twine)
    s.truelancer           = get("discovery.sources.truelancer",           s.truelancer)
    s.upwork               = get("discovery.sources.upwork",               s.upwork)
    s.jobicy               = get("discovery.sources.jobicy",               s.jobicy)
    s.working_nomads       = get("discovery.sources.working_nomads",       s.working_nomads)
    s.arc_dev              = get("discovery.sources.arc_dev",              s.arc_dev)
    s.indeed               = get("discovery.sources.indeed",               s.indeed)
    s.hitmarker            = get("discovery.sources.hitmarker",            s.hitmarker)

    # Email alert adapter toggles + classifier settings
    cfg.email.alert_adapters_careerjunction_alert    = get("email.alert_adapters.careerjunction_alert",    cfg.email.alert_adapters_careerjunction_alert)
    cfg.email.alert_adapters_executiveplacements_alert = get("email.alert_adapters.executiveplacements_alert", cfg.email.alert_adapters_executiveplacements_alert)
    cfg.email.alert_adapters_fiverr_alert            = get("email.alert_adapters.fiverr_alert",            cfg.email.alert_adapters_fiverr_alert)
    cfg.email.alert_adapters_freelancer_alert        = get("email.alert_adapters.freelancer_alert",        cfg.email.alert_adapters_freelancer_alert)
    cfg.email.alert_adapters_twine_alert             = get("email.alert_adapters.twine_alert",             cfg.email.alert_adapters_twine_alert)
    cfg.email.alert_adapters_generic_alert           = get("email.alert_adapters.generic_alert",           cfg.email.alert_adapters_generic_alert)
    cfg.email.classifier_confidence_threshold        = get("email.classifier.confidence_threshold",        cfg.email.classifier_confidence_threshold)
    cfg.email.classifier_llm_fallback                = get("email.classifier.llm_fallback",                cfg.email.classifier_llm_fallback)

    # GitHub monitor
    cfg.github_monitor.enabled      = get("github_monitor.enabled",      cfg.github_monitor.enabled)
    cfg.github_monitor.seed_enabled = get("github_monitor.seed_enabled",  cfg.github_monitor.seed_enabled)

    # GitLab monitor
    cfg.gitlab_monitor.enabled      = get("gitlab_monitor.enabled",      cfg.gitlab_monitor.enabled)
    cfg.gitlab_monitor.seed_enabled = get("gitlab_monitor.seed_enabled", cfg.gitlab_monitor.seed_enabled)

    # Proactive outreach
    cfg.outreach.enabled = get("outreach.enabled", cfg.outreach.enabled)
    cfg.outreach.collaboration_enabled = get("outreach.collaboration_enabled", cfg.outreach.collaboration_enabled)

    # Source health auto-suppression
    cfg.scoring.source_auto_disable = get("scoring.source_auto_disable", cfg.scoring.source_auto_disable)

    # LLM business hours
    cfg.llm.business_hours_suppress      = get("llm.business_hours_suppress",      cfg.llm.business_hours_suppress)
    cfg.llm.business_hours_start         = get("llm.business_hours_start",         cfg.llm.business_hours_start)
    cfg.llm.business_hours_end           = get("llm.business_hours_end",           cfg.llm.business_hours_end)
    cfg.llm.business_hours_weekdays_only = get("llm.business_hours_weekdays_only", cfg.llm.business_hours_weekdays_only)

    return cfg


def load_config(path: str | Path = "config.yaml") -> AppConfig:
    """Load and validate config from a YAML file."""
    config_path = Path(path)
    if not config_path.exists():
        raise FileNotFoundError(f"Config file not found: {config_path}")

    with config_path.open() as f:
        raw = yaml.safe_load(f)

    return AppConfig.model_validate(raw)
