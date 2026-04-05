# Job Agent

An autonomous agent that discovers job listings across multiple job boards, applies to them, monitors a dedicated email inbox for responses, classifies inbound emails (rejection vs. non-rejection), and forwards non-rejections to your personal email.

Framework-agnostic — no MCP infrastructure required in the core pipeline.

---

## Architecture

```
config.yaml          ← non-secret runtime settings (roles, limits, polling)
credentials store    ← encrypted secrets (~/.job-agent/credentials.enc)
database             ← SQLite (jobs, applications, companies, learned_answers, …)
─────────────────────────────────────────────────────────────────────────────────────
job_agent/
  discovery/
    orchestrator.py  ← coordinates adapters, aggregates results, isolates failures
    handler.py       ← filters, deduplicates, classifies ATS type, resolves company, scores
    ats_classifier.py← classifies apply URL → ats_type + extracts board token
    base.py          ← BaseDiscoveryAdapter, @register, get_enabled_adapters
    run.py           ← run_discovery(config, db) — CLI entry point
    adapters/        ← mock_board (default), jobspy (disabled), rest stubs
  enrichment/
    runner.py        ← EnrichmentRunner — orchestrates providers per company
    providers/       ← Layoffs.fyi (Airtable), Glassdoor (HTTP), Levels.fyi (internal API)
  scoring/
    scorer.py        ← JobScorer — deterministic (company + job signals, disqualifiers)
    schemas.py       ← SignalResult, ScoringResult
    run.py           ← rescore_all(config, db) — CLI entry point
  candidate/
    profile.py       ← CandidateProfile model, load_profile(), save_profile()
  ats/
    base.py          ← ATSAdapter (abstract: detect, get_form, submit)
    schemas.py       ← FormSpec, FormQuestion, FilledForm, FilledAnswer, ApplicationResult
    resolver.py      ← AnswerResolver — 4-level priority chain (profile → learned → LLM → blocked)
    mock_board.py    ← MockBoardATSAdapter (localhost:8889, safe testing)
    greenhouse.py    ← GreenhouseAdapter (Greenhouse Board API)
    lever.py         ← LeverAdapter
  application/
    runner.py        ← ApplicationRunner — drives pending → submitted state machine
  llm/
    client.py        ← LLMClient — Ollama /api/generate wrapper (3 retries, backoff)
    answer.py        ← generate_answer(), normalize_answer(), is_same_question()
  utils/
    ip_rotator.py    ← IPRotator — shell-command-based VPN/proxy rotation
  email/             ← stub — Phase 5
  database/
    tracker.py       ← DatabaseTracker (SQLite wrapper)
    migration.py     ← apply_migration() → apply_phase4_migration() → apply_settings_migration() → apply_phase4e_migration()
  credentials/
    store.py         ← CredentialsStore (encrypted get/set/delete)
  config.py          ← AppConfig, load_config()
─────────────────────────────────────────────────────────────────────────────────────
dashboard/
  api/main.py        ← FastAPI app (port 8000)
  api/routes/        ← overview, jobs, companies, applications, profile, settings
  frontend/          ← Vue 3 + Vite SPA (port 5173)
─────────────────────────────────────────────────────────────────────────────────────
tools/
  mock_board/        ← Standalone mock job board for safe local testing (port 8889)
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
| `localhost:8889/*` | `mock_board` |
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

## Application Flow

### Candidate profile

The candidate profile is persisted as a single row in SQLite and loaded at apply-time. Set it once:

```python
from job_agent.candidate.profile import CandidateProfile, save_profile
from job_agent.database.tracker import DatabaseTracker
from job_agent.database.migration import apply_migration
from pathlib import Path

db_path = Path("~/.job-agent/tracker.db").expanduser()
apply_migration(db_path)

with DatabaseTracker(db_path) as db:
    save_profile(db, CandidateProfile(
        first_name="Jane",
        last_name="Doe",
        email="jane@example.com",
        phone="+27 82 000 0000",
        work_authorizations=["ZA"],   # ISO 3166-1 alpha-2 codes
        requires_sponsorship=False,
        salary_floor=80_000,
        salary_currency="ZAR",
        remote_ok=True,
        locations=["Cape Town"],
        linkedin_url="https://linkedin.com/in/janedoe",
        resume_path="/home/jane/resume.pdf",
        currently_employed=False,     # True (default) fills current_company on forms
    ))
```

Set `currently_employed=False` when between jobs. The answer resolver will respond `"N/A"` to required "current company" fields and skip optional ones, preventing stale learned answers from filling in a previous employer.

### Answer resolution

`AnswerResolver` fills each form question through a 4-level priority chain:

| Level | Source | Confidence |
|-------|--------|-----------|
| 1 | `CandidateProfile` direct mapping | 1.0 |
| 2a | `learned_answers` table — exact SHA-256 fingerprint | 0.9 |
| 2b | `learned_answers` — LLM semantic match (if LLM available) | 0.85 |
| 3 | LLM textarea generation (if LLM available, textarea only) | 0.7 |
| 4 | **Blocked** (required field, no answer) or **Skipped** (optional) | — |

Work-authorisation questions are jurisdiction-aware: `"authorized to work in the UK?"` checks `"GB"` against `work_authorizations` — not a blanket yes/no.

Blocked questions are stored in the `blocked_questions` table and the application moves to `needs_input` state until resolved.

### Application state machine

```
pending → form_fetched → ready_to_submit → submitted
                       ↘ needs_input → ready_to_submit
```

Transitions are forward-only. `ApplicationRunner.run(job_id)` returns the final state string.

### Submission audit log

After a successful submit, the full answer set and tailored CV are persisted to the `applications` row:

- `submitted_form_json` — every answer with `source` (`profile` | `learned_exact` | `learned_semantic` | `llm`) and `confidence`
- `tailored_cv_json` — the structured dict passed to the renderer

The dashboard Applications view exposes this via a click-through side panel. The tailored CV PDF is regenerated on demand at `GET /api/applications/{id}/cv.pdf`.

### LLM backend

Phase 4c uses a local [Ollama](https://ollama.ai) instance (`http://localhost:11434`, model `qwen2.5`). No cloud API calls.

```python
from job_agent.llm.client import LLMClient
llm = LLMClient(base_url="http://localhost:11434", model="qwen2.5")
```

Inject into `AnswerResolver` and `ApplicationRunner` via constructor. All three components function without an LLM — only Level 2b and Level 3 resolution are skipped.

---

## Dashboard

A local Vue 3 + FastAPI web UI for monitoring and controlling the agent.

```bash
# Terminal 1 — API backend
uvicorn dashboard.api.main:app --reload --port 8000

# Terminal 2 — Frontend dev server
cd dashboard/frontend && npm run dev
# Opens at http://localhost:5173
```

**Views:**

| View | Description |
|------|-------------|
| Overview | KPIs (discovered, applied, response rate, interviews), blocked alert |
| Jobs | Filterable job table, score breakdown side panel, click-through to ATS |
| Companies | Enriched company profiles (Glassdoor, layoff risk, Levels salary) |
| Applications | Submission history + blocked queue; click any row to open audit trail (answers + source + confidence), cover letter, and tailored CV PDF link |
| Profile | Candidate profile editor + portfolio CRUD |
| Settings | Score weight sliders, application limits, candidate defaults |

When applications are blocked waiting for answers to custom ATS questions, they appear in the Applications view with pre-filled LLM suggestions. Accepting or editing an answer writes it to the learned answer bank for future applications.

---

## Mock Board (safe local testing)

A standalone fake job board that lets you run the full agent pipeline without risking real applications. The apply endpoint validates forms and logs submissions to stdout — nothing is saved.

```bash
# Start the mock board (required before running discovery in dev)
uvicorn tools.mock_board.main:app --port 8889 --reload

# Browse fake listings
open http://localhost:8889
```

The mock board serves 15 fake jobs covering every scoring and resolution path: clean auto-apply, textarea blocking, SA work auth resolution, salary disqualification, and location disqualification. Mock companies have hardcoded enrichment data so the scoring engine runs without hitting real APIs.

**To switch to real job boards:** set `mock_board: false` and `jobspy: true` in `config.yaml`.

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
    mock_board: true     # safe local testing (start tools/mock_board first)
    jobspy: false        # enable for real job boards
    remoteok: false      # stub
    remotive: false      # stub
    hn_who_is_hiring: false  # stub
    greenhouse: false    # stub
    lever: false         # stub
  mock_board:
    base_url: "http://localhost:8889"
    board_token: "mock"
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
# With mock board (default during development)
uvicorn tools.mock_board.main:app --port 8889 &
python -m job_agent.discovery.run

# With real job boards — set jobspy: true, mock_board: false in config.yaml first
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

### New ATS adapter

1. Create `job_agent/ats/<name>.py`, subclass `ATSAdapter` from `job_agent.ats.base`
2. Implement `detect(apply_url) -> bool`, `get_form(job) -> FormSpec`, `submit(job, filled_form) -> ApplicationResult`
3. Register in the adapter list passed to `ApplicationRunner`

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
