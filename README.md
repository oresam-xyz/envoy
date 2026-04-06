# Job Agent

An autonomous agent that discovers job listings, applies to them, monitors a dedicated Gmail inbox for employer responses, classifies and links incoming emails to applications, advances application state automatically, and sends Discord notifications for notable emails.

Framework-agnostic — no MCP infrastructure required in the core pipeline.

---

## Architecture

```
config.yaml          ← non-secret runtime settings (roles, limits, polling)
credentials store    ← encrypted secrets (~/.envoy/credentials.enc)
database             ← SQLite (jobs, applications, companies, email_log, learned_answers, …)
─────────────────────────────────────────────────────────────────────────────────────
envoy/
  discovery/
    orchestrator.py  ← coordinates adapters, aggregates results, isolates failures
    handler.py       ← filters, deduplicates, classifies ATS type, resolves company, scores
    ats_classifier.py← classifies apply URL → ats_type + extracts board token
    dedup.py         ← compute_dedup_hash, is_duplicate, find_cross_source_duplicate
    base.py          ← BaseDiscoveryAdapter, @register, get_enabled_adapters
    run.py           ← run_discovery(config, db) — CLI entry point
    adapters/
      mock_board.py  ← local test board (default during dev, port 8889)
      jobspy.py      ← Indeed SA via JobSpy (disabled by default)
      remoteok.py    ← RemoteOK public JSON API
      remotive.py    ← Remotive API (6-hour cache)
      greenhouse.py  ← Greenhouse Board API (secondary — DB-driven board tokens)
      lever.py       ← Lever Posting API (secondary — DB-driven board tokens)
      indeed.py      ← Indeed via Chrome CDP + SmartApply (semi-automated)
      hn_who_is_hiring.py ← stub
  enrichment/
    runner.py        ← EnrichmentRunner — orchestrates providers per company
    providers/       ← Layoffs.fyi (Airtable), Glassdoor (HTTP), Levels.fyi (internal API)
  scoring/
    scorer.py        ← JobScorer — deterministic (company + job signals, disqualifiers)
    schemas.py       ← SignalResult, ScoringResult
    run.py           ← rescore_all(config, db) — CLI entry point
  candidate/
    profile.py       ← CandidateProfile model, load_profile(), save_profile()
  resume/
    extractor.py     ← LLM-powered structured data extraction from PDF résumé
    renderer.py      ← Jinja2 + WeasyPrint PDF renderer
    tailor.py        ← tailors rendered résumé to a specific job description
    cover_letter.py  ← LLM cover letter generator
  browser/
    manager.py       ← BrowserManager — CDP connection to persistent Chrome profile
  captcha/
    solver.py        ← CaptchaSolver — Cloudflare Turnstile (2captcha) + reCAPTCHA (vision LLM)
  ats/
    base.py          ← ATSAdapter (abstract: detect, get_form, submit) + ATSBlockedError
    schemas.py       ← FormSpec, FormQuestion, FilledForm, FilledAnswer, ApplicationResult
    resolver.py      ← AnswerResolver — 4-level priority chain (profile → learned → LLM → blocked)
    mock_board.py    ← MockBoardATSAdapter (localhost:8889, safe testing)
    greenhouse.py    ← GreenhouseAdapter (Greenhouse Board API)
    lever.py         ← LeverAdapter (scrape + multipart POST)
    indeed.py        ← IndeedAdapter (SmartApply via Playwright CDP)
  application/
    runner.py        ← ApplicationRunner — drives pending → submitted state machine
  llm/
    client.py        ← LLMClient — Ollama /api/generate wrapper (3 retries, backoff)
    answer.py        ← generate_answer(), normalize_answer(), is_same_question()
  email/
    monitor.py       ← EmailMonitor — History API polling, linking, classification, state advance
    classifier.py    ← EmailClassifier — keyword heuristics + LLM fallback
    gmail_client.py  ← GmailClient — thin Gmail v1 REST API wrapper
    notifier.py      ← DiscordNotifier — best-effort Discord webhook for notable emails
  utils/
    ip_rotator.py    ← IPRotator — shell-command-based VPN/proxy rotation
    currency.py      ← exchange rate fetching + salary floor conversion
  database/
    tracker.py       ← DatabaseTracker (SQLite wrapper)
    migration.py     ← incremental migrations (base → phase4 → settings → phase4e → phase5a → phase10g)
  credentials/
    store.py         ← CredentialsStore (encrypted get/set/delete)
  config.py          ← AppConfig, load_config()
─────────────────────────────────────────────────────────────────────────────────────
dashboard/
  api/main.py        ← FastAPI app (port 8000)
  api/routes/        ← overview, jobs, companies, applications, emails, profile, settings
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

### Implemented adapters

| Adapter | Type | Source |
|---------|------|--------|
| `jobspy` | Primary | Indeed SA via python-jobspy |
| `remoteok` | Primary | RemoteOK public JSON API |
| `remotive` | Primary | Remotive API (6-hour local cache) |
| `greenhouse` | Secondary | Greenhouse Board API (board tokens discovered from primary results) |
| `lever` | Secondary | Lever Posting API (board tokens discovered from primary results) |
| `indeed` | Primary | Indeed SmartApply via Chrome CDP (semi-automated) |
| `mock_board` | Primary | Local test board — safe dev testing |
| `hn_who_is_hiring` | Primary | stub |

Secondary adapters run after primaries. They read board tokens stored on company records by primary adapters (e.g. when a RemoteOK listing links to `jobs.lever.co/acme/...`, the Lever secondary adapter will subsequently fetch the full Acme board). No seed list needed — boards accumulate organically.

### JobSpy adapter

Scrapes **Indeed** for South African listings.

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
| `smartapply.indeed.com/*` | `indeed` |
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
from envoy.credentials.store import CredentialsStore
CredentialsStore().set("airtable_layoffs_api_key", "<key>")
```

If the provider returns 401/403, the key has rotated — re-extract it.

### Levels.fyi endpoint

Levels.fyi has no public API. The provider hits an internal endpoint observed via devtools. If it stops returning data:

1. Open `https://www.levels.fyi/company/stripe/` in Chrome with DevTools → Network → Fetch/XHR
2. Find the request returning salary JSON (look for `p50`, `median`, `percentiles`)
3. Update `_PRIMARY_API_URL` in `envoy/enrichment/providers/levels.py`

### Running enrichment manually

```python
from envoy.enrichment import EnrichmentRunner
from envoy.config import load_config
from envoy.discovery.schemas import Company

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
python -m envoy.scoring.run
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
from envoy.candidate.profile import CandidateProfile, save_profile
from envoy.database.tracker import DatabaseTracker
from envoy.database.migration import apply_migration
from pathlib import Path

db_path = Path("~/.envoy/tracker.db").expanduser()
apply_migration(db_path)

with DatabaseTracker(db_path) as db:
    save_profile(db, CandidateProfile(
        first_name="Jane",
        last_name="Doe",
        email="jane@gmail.com",          # must be a Gmail address for email monitor
        phone="+27 82 000 0000",
        work_authorizations=["ZA"],       # ISO 3166-1 alpha-2 codes
        requires_sponsorship=False,
        salary_floor=80_000,
        salary_currency="ZAR",
        remote_ok=True,
        locations=["Cape Town"],
        linkedin_url="https://linkedin.com/in/janedoe",
        resume_path="/home/jane/resume.pdf",
        currently_employed=False,         # True (default) fills current_company on forms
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
pending → form_fetched → ready_to_submit → submitted ─┬─► interview_scheduled
                       ↘ needs_input → ready_to_submit  ├─► assessment_sent
                                                        ├─► offer_received
                                                        └─► rejected
```

Post-submission transitions are driven by the email monitor classifying inbound emails. Transitions are forward-only. `ApplicationRunner.run(job_id)` returns the final state string.

### Submission audit log

After a successful submit, the full answer set and tailored CV are persisted to the `applications` row:

- `submitted_form_json` — every answer with `source` (`profile` | `learned_exact` | `learned_semantic` | `llm`) and `confidence`
- `tailored_cv_json` — the structured dict passed to the renderer

The dashboard Applications view exposes this via a click-through side panel. The tailored CV PDF is regenerated on demand at `GET /api/applications/{id}/cv.pdf`.

### LLM backend

Phase 4c uses a local [Ollama](https://ollama.ai) instance (`http://localhost:11434`, model `qwen2.5`). No cloud API calls.

```python
from envoy.llm.client import LLMClient
llm = LLMClient(base_url="http://localhost:11434", model="qwen2.5")
```

Inject into `AnswerResolver` and `ApplicationRunner` via constructor. All three components function without an LLM — only Level 2b and Level 3 resolution are skipped.

---

## Email Monitor

Polls a dedicated Gmail inbox for employer responses using the **Gmail History API** (cursor-based, independent of read/unread state). Classifies inbound emails, links them to application records, advances application state, and fires Discord notifications.

### How it works

```
EmailMonitor.poll()
      │
      ├─ list_message_ids_since(history_id)   ← History API — only new messages
      │
      │  for each new message:
      ├─ _link_application()
      │    1. +app{id} tag in To: header      ← direct DB lookup
      │    2. gmail_thread_id match           ← stored at auto-ack time
      │    3. unlinked                        ← logged for manual review
      │
      ├─ EmailClassifier.classify()
      │    1. keyword heuristics (fast, ~80% coverage)
      │    2. LLM fallback for ambiguous cases (if LLM available)
      │    → (category, confidence)
      │
      ├─ if confidence ≥ 0.7 and linked:
      │    update_application_email_status()  ← email_status + last_email_at
      │    _advance_application_state()       ← state machine transition
      │
      └─ if confidence ≥ 0.7:
           DiscordNotifier.notify()           ← fires for all notable categories
```

### Email categories

| Category | State transition | Discord |
|----------|-----------------|---------|
| `interview_invite` | → `interview_scheduled` | 📅 Interview Invite |
| `offer` | → `offer_received` | 🎉 Job Offer (@here) |
| `assessment` | → `assessment_sent` | 📝 Assessment |
| `follow_up_needed` | — | ❗ Follow-up Needed |
| `unknown` | — | ❓ Unknown Email |
| `automated_ack` | — | silent |
| `rejection` | → `rejected` | silent |

### `+app{id}` addressing

`ApplicationRunner` fills the form email field with `{user}+app{application_id}@gmail.com`. Gmail routes all `+*` variants to the same inbox; the `To:` header preserves the tag so the monitor can link replies directly to the application without any text parsing.

This is opportunistic — some ATS platforms strip `+` suffixes. The thread-id fallback handles those cases.

### Gmail credentials setup

1. Create a Google Cloud project and enable the Gmail API
2. Create OAuth 2.0 credentials (Desktop app)
3. Run the OAuth flow and obtain a refresh token with scopes:
   - `https://www.googleapis.com/auth/gmail.readonly`
   - `https://www.googleapis.com/auth/gmail.modify`
4. Store credentials:

```python
from envoy.credentials.store import CredentialsStore
store = CredentialsStore()
store.set("gmail_client_id",     "<client_id>")
store.set("gmail_client_secret", "<client_secret>")
store.set("gmail_refresh_token", "<refresh_token>")
```

### Discord notifications setup

```python
from envoy.credentials.store import CredentialsStore
CredentialsStore().set("discord_webhook_url", "https://discord.com/api/webhooks/...")
```

Rejections and automated acks are silent. Offers trigger `@here`. All errors are swallowed and logged — a failed Discord post never interrupts the monitor.

### Running the monitor

```python
from envoy.email.monitor import EmailMonitor
from envoy.database.tracker import DatabaseTracker
from envoy.credentials.store import CredentialsStore
from envoy.candidate.profile import load_profile

db = DatabaseTracker()
store = CredentialsStore()
profile = load_profile(db)

monitor = EmailMonitor(db=db, credentials_store=store, candidate_email=profile.email)
results = monitor.poll()   # call on a schedule (e.g. every 5 minutes via orchestrator)
```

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
| Overview | KPIs: discovered, applied, interviews, offers, rejections, response rate, blocked count, needs-attention count |
| Jobs | Filterable job table, score breakdown side panel, click-through to ATS |
| Companies | Enriched company profiles (Glassdoor, layoff risk, Levels salary) |
| Applications | Submission history with state + email status badges; blocked queue; click any row to open audit trail |
| Profile | Candidate profile editor + portfolio CRUD |
| Settings | Score weight sliders, application limits, candidate defaults |

**Application detail panel tabs:**

- **Details** — meta (state, email status, adapter, external ID, submitted date), submitted answers with source + confidence, cover letter, tailored CV PDF link
- **Emails** — all classified emails linked to this application: category badges, relative timestamps, expandable body snippets, dismiss button for `follow_up_needed` / `unknown`

The nav bar Applications link shows a combined badge: `blocked_count + needs_attention`. The badge clears as items are resolved or dismissed.

**API routes:**

| Method | Path | Description |
|--------|------|-------------|
| GET | `/api/overview` | KPI counts including interviews, offers, rejections, needs_attention |
| GET | `/api/applications` | Paginated list; `exclude_rejected=true` by default; pass `state=rejected&exclude_rejected=false` to see rejections |
| GET | `/api/applications/{id}` | Full detail including email_status, last_email_at |
| GET | `/api/emails` | Paginated email_log; filterable by application_id, category, actioned |
| POST | `/api/emails/{id}/action` | Mark email actioned (clears needs_attention badge) |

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

Secrets are stored encrypted at `~/.envoy/credentials.enc`. Set your master password before use:

```bash
export JOB_AGENT_MASTER_PASSWORD="your-strong-password"
```

Add to your shell profile to persist across sessions.

```python
from envoy.credentials.store import CredentialsStore

store = CredentialsStore()
store.set("airtable_layoffs_api_key", "key...")
store.get("airtable_layoffs_api_key")
store.delete("airtable_layoffs_api_key")
```

### Credentials reference

| Key | Used by |
|-----|---------|
| `airtable_layoffs_api_key` | Layoffs.fyi enrichment provider |
| `gmail_client_id` | Email monitor |
| `gmail_client_secret` | Email monitor |
| `gmail_refresh_token` | Email monitor |
| `discord_webhook_url` | Discord notifications |
| `greenhouse_api_key` | Greenhouse ATS adapter (optional) |
| `lever_api_key` | Lever ATS adapter (optional) |

### Configuration

```yaml
candidate:
  roles: ["Software Engineer", "Backend Engineer"]
  locations: ["Cape Town", "Remote"]
  remote_ok: true

limits:
  max_applications_per_day: 20
  min_match_score: 0.6

discovery:
  sources:
    mock_board: true     # safe local testing (start tools/mock_board first)
    jobspy: false        # Indeed SA via python-jobspy
    remoteok: true       # RemoteOK public API
    remotive: false      # Remotive API
    hn_who_is_hiring: false  # stub
    greenhouse: false    # secondary — enable once board tokens accumulate
    lever: false         # secondary — enable once board tokens accumulate
    indeed: false        # Chrome CDP + SmartApply (requires Chrome logged in)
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
python -m envoy.discovery.run

# With real job boards — set jobspy: true, mock_board: false in config.yaml first
python -m envoy.discovery.run
```

### Re-score all jobs

```bash
python -m envoy.scoring.run
```

### Run tests

```bash
# Unit tests (no network)
pytest tests/ -m "not integration"

# Integration tests (live network, some require credentials)
pytest tests/ -m integration

# With coverage
pytest tests/ -v --cov=envoy
```

---

## Extending the Agent

### New discovery adapter

1. Create `envoy/discovery/adapters/<name>.py`
2. Subclass `BaseDiscoveryAdapter` and apply `@register`:

```python
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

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

1. Create `envoy/enrichment/providers/<name>.py`, subclass `BaseEnrichmentProvider`
2. Add `my_provider: bool = False` to `EnrichmentProvidersConfig` in `config.py`
3. Add the instantiation block to `EnrichmentRunner._build_providers()` in `runner.py`

### New ATS adapter

1. Create `envoy/ats/<name>.py`, subclass `ATSAdapter` from `envoy.ats.base`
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
