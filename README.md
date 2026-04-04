# Job Agent

An autonomous agent that discovers job listings across multiple job boards, applies to them, monitors a dedicated email inbox for responses, classifies inbound emails (rejection vs. non-rejection), and forwards non-rejections to your personal email.

Framework-agnostic — no MCP infrastructure required in the core pipeline.

---

## Architecture

```
config.yaml          ← non-secret runtime settings (roles, limits, polling)
credentials store    ← encrypted secrets (~/.job-agent/credentials.enc)
database             ← SQLite tracker (jobs, applications, status history, companies)
─────────────────────────────────────────────────────────────────────────────────────
job_agent/
  discovery/
    orchestrator.py  ← coordinates adapters, aggregates results, isolates failures
    handler.py       ← filters, deduplicates, classifies ATS type, resolves company, persists
    ats_classifier.py← classifies apply URL → ats_type + extracts board token
    base.py          ← BaseDiscoveryAdapter, @register, get_enabled_adapters
    run.py           ← run_discovery(config, db) — CLI + Phase 6 entry point
    adapters/        ← one file per source (jobspy implemented; rest stubs)
  enrichment/
    runner.py        ← EnrichmentRunner — orchestrates providers per company
    providers/       ← Layoffs.fyi (Airtable), Glassdoor (HTTP), Levels.fyi (internal API)
  scoring/
    scorer.py        ← JobScorer — deterministic (company + job signals, disqualifiers)
    schemas.py       ← ScoringCandidateProfile, SignalResult, ScoringResult
    run.py           ← rescore_all(config, db) — CLI + Phase 6 entry point
  utils/
    ip_rotator.py    ← IPRotator — shell-command-based VPN/proxy rotation
  ats/               ← ATS adapters for application submission (Phase 3)
  email/             ← inbox monitor, rejection classifier, forwarder (Phase 5)
  database/
    tracker.py       ← DatabaseTracker (SQLite wrapper)
    migration.py     ← apply_migration()
  credentials/
    store.py         ← CredentialsStore (encrypted get/set/delete)
  config.py          ← AppConfig, load_config()
```

---

## Discovery Pipeline

Each discovery run passes through three layers:

```
run_discovery(config, db)
      │
      ▼
DiscoveryOrchestrator          ← loads enabled adapters, handles per-adapter failures
      │
      │  adapter.fetch() → list[Job]
      │
      ▼
DiscoveryHandler               ← per-job pipeline:
  1. filter      role match (title contains candidate role) + location/remote
  2. dedup       SHA-256 hash of (company, title, apply_url) — checked against DB
  3. classify    classify_ats(apply_url) → greenhouse / lever / workday / email / unknown
                 extract_board_token()   → store slug on company record
  4. resolve     resolve_company() → lookup by domain → normalised name → create + enrich
  5. persist     upsert_job(ats_type=...) + update_job_dedup_hash()
  6. score       JobScorer.score() → update_job_score() + update_company_match_score()
```

### JobSpy Adapter

The only implemented adapter. Scrapes **Indeed** for South African listings.

```
for each search_term:
    [optional] IPRotator.rotate()  ← VPN rotation between terms
    scrape_jobs(["indeed"], term, location, results_wanted, hours_old)
    → DataFrame → list[Job]

intra-adapter dedup (seen_ids) before returning
```

Sites evaluated and excluded:
| Site | Reason excluded |
|------|-----------------|
| LinkedIn | Returns no job descriptions (`nan`) — useless for JD-based matching |
| Glassdoor | Hard-fails for South Africa — missing from JobSpy's country enum |
| Google Jobs | Rate-limited immediately (429) |
| ZipRecruiter | Zero results for South Africa |

### ATS Classification

Apply URLs are classified at discovery time so the right adapter is selected at apply time:

| URL pattern | ATS type |
|-------------|----------|
| `boards.greenhouse.io/*` | `greenhouse` |
| `jobs.lever.co/*` | `lever` |
| `*.greenhouse.io/*` | `greenhouse` |
| `*.lever.co/*` | `lever` |
| `*.workday.com/*` | `workday` |
| `*.myworkdayjobs.com/*` | `workday` |
| `mailto:*` | `email` |
| anything else | `unknown` |

Board slugs (e.g. `stripe` from `boards.greenhouse.io/stripe/...`) are extracted and stored in the company's `raw_json` so the Greenhouse/Lever adapters can discover targets organically without seed data.

---

## Company Enrichment

When a new company is seen during discovery, three providers run automatically and populate the company record in SQLite.

| Provider | Data | Credentials required |
|----------|------|----------------------|
| Layoffs.fyi | `layoff_flag`, `layoff_date`, `layoff_size` | Airtable API key (free, extract from devtools) |
| Glassdoor | `glassdoor_rating`, `glassdoor_ceo_approval`, `glassdoor_review_count`, interview signals | None |
| Levels.fyi | `eng_salary_p25/p50/p75`, `equity_typical`, `bonus_typical` | None |

Enriched data is cached in SQLite and refreshed after `company_cache_ttl_days` (default: 7 days).

### Layoffs.fyi setup

1. Open [layoffs.fyi](https://layoffs.fyi) with DevTools → Network tab
2. Filter by `airtable.com`
3. Copy the `Authorization: Bearer <KEY>` value from any request
4. Store it:

```python
from job_agent.credentials.store import CredentialsStore
CredentialsStore().set("airtable_layoffs_api_key", "<key>")
```

If the provider returns 401/403, the key has rotated — re-extract it.

### Levels.fyi endpoint

Levels.fyi has no public API. The provider hits an internal endpoint observed via devtools. If it stops returning data:

1. Open `https://www.levels.fyi/company/stripe/` in Chrome with DevTools → Network → Fetch/XHR
2. Find the request returning salary JSON (look for `p50`, `median`, `percentiles`)
3. Update `_PRIMARY_API_URL` in `job_agent/enrichment/providers/levels.py`

### Running enrichment manually

```python
from job_agent.enrichment import EnrichmentRunner
from job_agent.config import load_config
from job_agent.discovery.schemas import Company

runner = EnrichmentRunner(load_config())
results = runner.enrich(Company(name="Stripe", domain="stripe.com", id=1))
print(company.glassdoor_rating, company.eng_salary_p50, company.layoff_flag)
```

---

## Scoring

Every job is scored immediately after it is persisted. The score is a blend of a company-level sub-score and a job-level sub-score, controlled by `scoring.company_job_blend` (default 0.5).

### Hard disqualifiers (score = 0, flagged in DB)

| Condition | Reason stored |
|-----------|---------------|
| Company is blacklisted | `company_blacklisted: <reason>` |
| Previously applied and outcome was `rejected` or `ghosted` | `previously_applied: <outcome>` |
| `salary_max` < `salary_floor` | `salary_below_floor` |
| On-site job, location not in candidate locations | `location_mismatch` |

### Company signals

| Signal | Data source | Weight (default) |
|--------|-------------|-----------------|
| Stability | `layoff_flag`, `layoff_date`, `headcount_trend` | 0.35 |
| Culture | `glassdoor_rating`, `glassdoor_review_count` | 0.35 |
| Compensation | `eng_salary_p50` vs `salary_floor` | 0.20 |
| Funding | `funding_stage`, `last_funding_date` | 0.10 |

### Job signals

| Signal | Data source | Weight (default) |
|--------|-------------|-----------------|
| Salary | `salary_min/max` (fallback: company `eng_salary_p50`) | 0.40 |
| Recency | `posted_at` | 0.35 |
| Remote | `remote` vs `candidate.remote_ok` + locations | 0.25 |

Signals are re-weighted over the contributed subset — missing data never penalises a job. All weights are configurable in `config.yaml` under `scoring.weights`.

### Re-scoring

```bash
python -m job_agent.scoring.run
```

Re-scores all non-disqualified jobs in the database using current config weights. Useful after tuning weights or updating enrichment data.

### Configuration

```yaml
scoring:
  company_job_blend: 0.5   # 0.0 = job signals only, 1.0 = company signals only
  weights:
    # Company signals (sum to 1.0)
    stability:    0.35
    culture:      0.35
    compensation: 0.20
    funding:      0.10
    # Job signals (sum to 1.0)
    salary:       0.40
    recency:      0.35
    remote:       0.25
```

---

## Setup

### Prerequisites

- Python 3.11+
- pip

### Install

```bash
pip install -e ".[dev]"
pip install python-jobspy
```

### Credentials store

Secrets are stored encrypted at `~/.job-agent/credentials.enc`. Set your master password before use:

```bash
export JOB_AGENT_MASTER_PASSWORD="your-strong-password"
```

Add to your shell profile to persist across sessions.

```python
from job_agent.credentials.store import CredentialsStore

store = CredentialsStore()
store.set("airtable_layoffs_api_key", "key...")
store.get("airtable_layoffs_api_key")
store.delete("airtable_layoffs_api_key")
```

### Configuration

```yaml
candidate:
  roles: ["Software Engineer", "Backend Engineer"]
  locations: ["Cape Town", "Remote"]
  remote_ok: true
  salary_floor: 0

limits:
  max_applications_per_day: 20
  min_match_score: 0.6

discovery:
  sources:
    jobspy: true
    remoteok: false      # stub
    remotive: false      # stub
    hn_who_is_hiring: false  # stub
    greenhouse: false    # stub
    lever: false         # stub
  jobspy:
    search_terms: ["software engineer", "backend engineer"]
    location: "South Africa"
    results_wanted: 50
    hours_old: 72
  ip_rotation:
    enabled: false
    command: ""          # e.g. "mullvad relay set location us"
    wait_seconds: 10
  company_cache_ttl_days: 7

enrichment:
  providers:
    layoffs_fyi: true
    glassdoor: true
    levels_fyi: true
  glassdoor:
    use_playwright: false   # set true if plain HTTP stops working
    timeout_seconds: 15
    max_retries: 3
```

### Run discovery

```bash
python -m job_agent.discovery.run
```

### Re-score all jobs

```bash
python -m job_agent.scoring.run
```

### Run tests

```bash
# Unit tests (no network)
pytest tests/ -m "not integration"

# Integration tests (live network, some require credentials)
pytest tests/ -m integration

# With coverage
pytest tests/ -v --cov=job_agent
```

---

## Extending the Agent

### New discovery adapter

1. Create `job_agent/discovery/adapters/<name>.py`
2. Subclass `BaseDiscoveryAdapter` and apply `@register`:

```python
from job_agent.discovery.base import BaseDiscoveryAdapter, register
from job_agent.discovery.schemas import Job

@register
class MyBoardAdapter(BaseDiscoveryAdapter):
    name = "myboard"   # must match DiscoverySourcesConfig field name

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        ...
```

3. Add `myboard: bool = False` to `DiscoverySourcesConfig` in `config.py`
4. Enable in `config.yaml` under `discovery.sources.myboard: true`

### New enrichment provider

1. Create `job_agent/enrichment/providers/<name>.py`, subclass `BaseEnrichmentProvider`
2. Add `my_provider: bool = False` to `EnrichmentProvidersConfig` in `config.py`
3. Add the instantiation block to `EnrichmentRunner._build_providers()` in `runner.py`

### New ATS adapter (Phase 3)

1. Create `job_agent/ats/<name>.py`, subclass `ATSAdapter` from `job_agent.ats.base`
2. Register in the adapter registry (Phase 3)

---

## Job Board Research

### Discovery + apply (via API)

| Board | URL | API |
|-------|-----|-----|
| Greenhouse | boards.greenhouse.io | Job Board API (public) + Candidates API (apply) |
| Lever | hire.lever.co | Jobs API (public) + application endpoint |
| SmartRecruiters | smartrecruiters.com | Full public REST API (key required) |
| BambooHR | bamboohr.com | REST API (key required) |

### Discovery only

| Board | URL | Notes |
|-------|-----|-------|
| RemoteOK | remoteok.com/api | Free public JSON API, no key |
| Remotive | remotive.com/api/remote-jobs | Free, no key, max 4 req/day |
| HN Who's Hiring | hn.algolia.com/api/v1 | Free, no key, monthly thread |
| Indeed | indeed.com | Official MCP (beta); no public search API |
| Dice | dice.com | Official MCP (Jan 2026, no account needed) |
