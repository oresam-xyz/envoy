# Job Agent

An autonomous agent that discovers job listings, applies to them, monitors a dedicated Gmail inbox for employer responses, classifies and links incoming emails to applications, advances application state automatically, and sends Discord notifications for notable emails.

Framework-agnostic — no MCP infrastructure required in the core pipeline.

---

## Architecture

```
  config.yaml ──────────────┐
  credentials.enc ──────────┤  ~/.envoy/
  tracker.db (SQLite) ──────┘

┌──────────────────────────────────────────────────────────────────┐
│  DISCOVERY                                                        │
│                                                                   │
│  Primary adapters          Secondary adapters                     │
│  ┌──────────────────┐      ┌──────────────────────────────────┐  │
│  │ jobspy (Indeed)  │      │ greenhouse (board tokens from DB) │  │
│  │ remoteok         │─┐    │ lever      (board tokens from DB) │  │
│  │ remotive         │ │    │ smartrecruiters  (co. ids from DB)│  │
│  │ indeed (CDP)     │ │    └──────────────────────────────────┘  │
│  │ pnet (SA)        │ │              │                            │
│  │ careerjunction   │ │              │                            │
│  │ exec_placements  │ │              │                            │
│  │ hire_resolve     │ │              │                            │
│  │ emerge (SA)      │ │              │                            │
│  │ mock_board (dev) │ │              │                            │
│  └──────────────────┘ │              │                            │
│                        └──────────────┘                           │
│                               │  list[Job]                        │
│                               ▼                                   │
│                    DiscoveryOrchestrator                          │
│                               │                                   │
│                               ▼                                   │
│                    DiscoveryHandler                               │
│                      1. filter      (role + location)             │
│                      2. dedup       (SHA-256 hash)                │
│                      3. classify    (apply URL → ats_type)        │
│                      4. resolve     (company lookup + enrich)     │
│                      5. persist     (upsert_job)                  │
│                      6. score       (JobScorer)                   │
└────────────────────────────┬─────────────────────────────────────┘
                             │
                    ┌────────┴────────┐
                    │                 │
                    ▼                 ▼
   ┌────────────────────┐   ┌──────────────────────────────────────┐
   │  ENRICHMENT         │   │  SCORING                             │
   │                     │   │                                      │
   │  Layoffs.fyi        │   │  Company signals                     │
   │  (Airtable API)     │   │    stability  0.35                   │
   │                     │   │    culture    0.35                   │
   │  Glassdoor          │   │    salary     0.20                   │
   │  (HTTP scraper)     │   │    funding    0.10                   │
   │                     │   │                                      │
   │  Levels.fyi         │   │  Job signals                         │
   │  (internal API)     │   │    salary     0.40                   │
   │                     │   │    recency    0.35                   │
   │  → company record   │   │    remote     0.25                   │
   │    cached 7 days    │   │    role_fit   0.30 (domain match)    │
   └────────────────────┘   │                                      │
                             │  LLM fit signal  ±0.10 adjustment    │
                             │  (tech stack · seniority · red flags)│
                             │                                      │
                             │  Hard disqualifiers → score = 0      │
                             └──────────────────────────────────────┘
                                          │
                                 jobs above min_match_score
                                          │
                                          ▼
┌──────────────────────────────────────────────────────────────────┐
│  APPLICATION                                                      │
│                                                                   │
│  CandidateProfile ──────────────────────────────────┐            │
│  (SQLite, loaded at apply-time)                     │            │
│                                                     ▼            │
│  ApplicationRunner                         AnswerResolver        │
│    pending                                   L1  profile    1.0  │
│      │                                       L2a learned    0.9  │
│      ▼  get_form()                           L2b LLM match  0.85 │
│    form_fetched                              L3  LLM gen    0.7  │
│      │                                       L4  blocked         │
│      ▼  resolve answers                            │              │
│    ready_to_submit ──────────────────────► needs_input           │
│      │  submit()                           (dashboard resolves)  │
│      ▼                                                            │
│    submitted                                                      │
│      │  stored: submitted_form_json + tailored_cv_json           │
│                                                                   │
│  ATS adapters: mock_board · greenhouse · lever · indeed (CDP)    │
│               careerjunction · exec_placements · hire_resolve    │
│               emerge · smartrecruiters · email (mailto:)         │
│  Browser: Chrome persistent profile (port 9222)                  │
│  CAPTCHA: Turnstile (2captcha) · reCAPTCHA (vision LLM)         │
│  LLM: Ollama :11434  qwen2.5:32b  (answer gen + CV tailoring)   │
└──────────────────────────┬───────────────────────────────────────┘
                           │
                      submitted
                           │
                           ▼
┌──────────────────────────────────────────────────────────────────┐
│  EMAIL MONITOR                                                    │
│                                                                   │
│  Gmail History API ──► EmailMonitor.poll()                       │
│                              │                                    │
│                    Job alert adapters (Phase 5e)                  │
│                    detect() → parse() → DiscoveryHandler         │
│                    (board alert emails bypass classifier)         │
│                              │                                    │
│                    link to application                            │
│                    (+app{id} tag · thread_id · unlinked)         │
│                              │                                    │
│                    EmailClassifier                                │
│                    (keyword heuristics → LLM fallback)           │
│                              │                                    │
│            ┌─────────────────┼──────────────────────┐            │
│            ▼                 ▼                       ▼            │
│    state transition    email_log             DiscordNotifier      │
│    interview_scheduled  (always)             (notable only)       │
│    assessment_sent                                                │
│    offer_received                                                 │
│    rejected                                                       │
└──────────────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────────────┐
│  DASHBOARD                                                        │
│                                                                   │
│  Vue 3 + Vite  :5173  ◄──►  FastAPI  :8000  ◄──►  SQLite        │
│                                                                   │
│  Overview    · KPIs, response rate, blocked + attention badges   │
│  Jobs        · filterable table, score breakdown, ATS link       │
│  Companies   · Glassdoor rating, layoff risk, Levels salary      │
│  Applications· state badges, blocked queue, answer audit trail   │
│  Profile     · candidate editor, portfolio CRUD                  │
│  Settings    · score weight sliders, limits, preferences         │
└──────────────────────────────────────────────────────────────────┘
```

---

## Quick Start

### Prerequisites

- Python 3.11+
- Chrome with `--remote-debugging-port=9222` for ATS adapters that use Playwright

### Install

```bash
pip install -e ".[dev]"
```

### Credentials

Secrets are stored encrypted at `~/.envoy/credentials.enc`. Set a master password first:

```bash
export JOB_AGENT_MASTER_PASSWORD="your-strong-password"
```

```python
from envoy.credentials.store import CredentialsStore

store = CredentialsStore()
store.set("airtable_layoffs_api_key", "key...")
store.set("gmail_client_id", "...")
store.set("gmail_client_secret", "...")
store.set("gmail_refresh_token", "...")
store.set("discord_webhook_url", "https://discord.com/api/webhooks/...")
```

### Run

```bash
# Start the mock job board (needed for local dev)
uvicorn tools.mock_board.main:app --port 8889 --reload

# Run discovery
python -m envoy.discovery.run

# Start the dashboard
uvicorn dashboard.api.main:app --reload --port 8000  # terminal 1
cd dashboard/frontend && npm run dev                  # terminal 2
```
