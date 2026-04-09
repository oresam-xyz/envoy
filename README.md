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
│  │ remotive         │      │ greenhouse (board tokens from DB) │  │
│  │ pnet (SA)        │─┐    │ lever      (board tokens from DB) │  │
│  │ careerjunction   │ │    │ smartrecruiters  (co. ids from DB)│  │
│  │ exec_placements  │ │    └──────────────────────────────────┘  │
│  │ hire_resolve     │ │              │                            │
│  │ emerge (SA)      │ │              │                            │
│  │ wellfound        │ │              │                            │
│  │ peopleperhour    │ │              │                            │
│  │ freelancer       │ │              │                            │
│  │ hn_who_is_hiring │ │              │                            │
│  │ mock_board (dev) │ │              │                            │
│  └──────────────────┘ │              │                            │
│                        └──────────────┘                           │
│                               │  list[Job]                        │
│                               ▼                                   │
│                    DiscoveryOrchestrator                          │
│                               │                                   │
│                               ▼                                   │
│                    DiscoveryHandler                               │
│                      1. filter      (location / remote)           │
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
   │  Web search         │   │  Company signals                     │
   │  DDG news + LLM     │   │    stability  0.35                   │
   │  signal extraction  │   │    culture    0.35                   │
   │  (SA companies)     │   │    salary     0.20                   │
   │                     │   │    funding    0.10                   │
   │  → risk_signals[]   │   │                                      │
   │    on Company       │   │  Job signals                         │
   │  → company record   │   │    salary     0.40                   │
   │    cached 7 days    │   │    recency    0.35                   │
   │                     │   │    remote     0.25                   │
   │                     │   │    role_fit   0.30 (LLM fit)         │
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
│      ├─► unknown_ats  (no adapter found)     L2b LLM match  0.85 │
│      │                                       L3  LLM gen    0.7  │
│      ▼  get_form()                           L4  blocked         │
│    form_fetched                                    │              │
│      │  resolve answers                            │              │
│      │  tailor CV + cover letter (best-effort)     │              │
│      ├──────────────────────────────────────► needs_input        │
│      ▼                                        (dashboard resolves)│
│    ready_to_submit                                                │
│      │                                                            │
│      ▼  (runner stops here — manual apply via dashboard)         │
│    awaiting_approval ──── approve ──► submitted                  │
│                      └─── reject ──► rejected                    │
│      stored: submitted_form_json + tailored_cv_json              │
│                                                                   │
│  ATS adapters: mock_board · greenhouse · lever · pnet            │
│               careerjunction · exec_placements · hire_resolve    │
│               emerge · smartrecruiters · email (mailto:)         │
│               wellfound · peopleperhour · freelancer             │
│  Browser: Chrome persistent profile (port 9222)                  │
│  CAPTCHA: Turnstile (2captcha) · reCAPTCHA (vision LLM)         │
│  LLM: Ollama :11434  qwen2.5:7b   (answer gen + CV tailoring)   │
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
