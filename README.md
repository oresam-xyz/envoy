# Job Agent

An autonomous agent that discovers job listings, enriches company data, scores opportunities, applies to them, monitors a dedicated Gmail inbox for employer responses, classifies and links incoming emails to applications, advances application state automatically, and sends Discord notifications for notable events.

Also watches GitHub and GitLab org activity for pre-hiring signals and drafts proactive cold outreach for companies showing engineering growth before a job posting exists.

Framework-agnostic — no MCP infrastructure required in the core pipeline.

---

## Architecture

```
  config.yaml ──────────────┐
  credentials.enc ──────────┤  ~/.envoy/
  tracker.db (SQLite/WAL) ──┘

┌──────────────────────────────────────────────────────────────────────┐
│  DISCOVERY                                     (multithreaded)        │
│                                                                       │
│  Primary adapters                  Secondary adapters                 │
│  ┌─────────────────────────────┐   ┌──────────────────────────────┐  │
│  │ SA boards                   │   │ greenhouse  (DB board tokens) │  │
│  │   pnet · careerjunction     │   │ lever       (DB board tokens) │  │
│  │   exec_placements · indeed  │   │ smartrecruiters (DB co. ids)  │  │
│  │   hire_resolve · emerge     │   └──────────────────────────────┘  │
│  │ Global remote boards        │              │                       │
│  │   remotive · hitmarker      │─────────────►│                       │
│  │   hn_who_is_hiring          │              │                       │
│  │   working_nomads · jobicy   │              │                       │
│  │   jobspresso                │              │                       │
│  │ Startup / direct            │              │                       │
│  │   anthropic_jobs · mozilla  │              │                       │
│  │   arc_dev                   │              │                       │
│  │ Freelance platforms         │              │                       │
│  │   peopleperhour · freelancer│              │                       │
│  │   truelancer · twine        │              │                       │
│  │   upwork                    │              │                       │
│  │ Dev: mock_board             │              │                       │
│  └─────────────────────────────┘              │                       │
│                                               │  list[Job]            │
│                                               ▼                       │
│                                  DiscoveryOrchestrator                │
│                                               │                       │
│                                               ▼                       │
│                                  DiscoveryHandler                     │
│                                    1. filter      (location / remote) │
│                                    2. dedup       (SHA-256 hash +     │
│                                                    cross-source)      │
│                                    3. classify    (URL → ats_type)    │
│                                    4. resolve     (company lookup)    │
│                                    5. persist     (upsert_job)        │
│                                    6. score       (JobScorer)         │
│                                    7. alert parse (job alert emails)  │
└──────────────────────────────────────────┬───────────────────────────┘
                                           │
                              ┌────────────┴────────────┐
                              │                         │
                              ▼                         ▼
   ┌──────────────────────────────┐   ┌──────────────────────────────────┐
   │  ENRICHMENT                  │   │  SCORING                         │
   │                              │   │                                  │
   │  WebSearchEnrichmentProvider │   │  Company signals                 │
   │  DDG news + LLM extraction   │   │    stability  0.35               │
   │  (works for any company)     │   │    culture    0.35               │
   │                              │   │    salary     0.20               │
   │  → risk_signals[] on Company │   │    funding    0.10               │
   │  → company record cached     │   │                                  │
   │    7 days in SQLite          │   │  Job signals                     │
   │                              │   │    salary     0.40               │
   │  ContactLookupProvider       │   │    recency    0.35               │
   │  5-step email chain:         │   │    remote     0.25               │
   │  hint → website → GitHub     │   │    role_fit   0.30               │
   │    → DDG → pattern           │   │                                  │
   │                              │   │  LLM fit signal  ±0.10 adj.      │
   │  GitHub/GitLab signals       │   │  (tech stack · seniority ·       │
   │  merged into risk_signals[]  │   │   red flags · risk_signals)      │
   └──────────────────────────────┘   │                                  │
                                      │  Contract roles → ContractScorer │
                                      │  (rate_vs_market · IR35 ·        │
                                      │   extension likelihood)          │
                                      │                                  │
                                      │  Hard disqualifiers → score = 0  │
                                      └──────────────────────────────────┘
                                                    │
                                           jobs above min_match_score
                                                    │
                                                    ▼
┌──────────────────────────────────────────────────────────────────────┐
│  APPLICATION                                                          │
│                                                                       │
│  CandidateProfile ────────────────────────────────────┐              │
│  (SQLite — roles, skills, salary floor, resume, etc.) │              │
│                                                        ▼              │
│  ApplicationRunner                           AnswerResolver           │
│    pending                                     L1  profile    1.0    │
│      │                                         L2a learned    0.9    │
│      ├─► unknown_ats  (no adapter found)       L2b LLM match  0.85   │
│      │                                         L3  LLM gen    0.7    │
│      ▼  get_form()                             L4  blocked           │
│    form_fetched                                      │                │
│      │  resolve answers                              │                │
│      │  tailor CV + cover letter                     │                │
│      ├────────────────────────────────────────► needs_input          │
│      ▼                                          (dashboard resolves)  │
│    ready_to_submit                                                    │
│      │                                                                │
│      ├── auto_submit_enabled + can_auto_submit ──► submit() ──► submitted
│      │                                                                │
│      ▼  (manual path — awaiting candidate review)                    │
│    awaiting_approval ──── approve ──► submitted                      │
│                      └─── reject  ──► rejected                       │
│                                                                       │
│  Freelance platforms: bid budget tracking per platform,              │
│  auto-resets per configurable period (Upwork / Freelancer /          │
│  Truelancer / PPH — all manual-only, bid credits preserved)          │
│                                                                       │
│  Stored: submitted_form_json · tailored_cv_json                      │
│                                                                       │
│  ATS adapters                                                         │
│  ┌────────────────────────────────────────────────────────────────┐  │
│  │ httpx (Level 1)                                                 │  │
│  │   hire_resolve · exec_placements · email (mailto:)             │  │
│  │   lever · truelancer · freelancer · jobicy · twine             │  │
│  │   peopleperhour                                                 │  │
│  │ Playwright CDP (Level 2)                                        │  │
│  │   careerjunction · pnet · emerge · workday · upwork            │  │
│  │   smartrecruiters · indeed                                      │  │
│  │ Manual-only (awaiting_approval, no auto-submit)                 │  │
│  │   upwork · indeed · truelancer · jobicy                         │  │
│  │ Dev: mock_board · greenhouse                                    │  │
│  └────────────────────────────────────────────────────────────────┘  │
│                                                                       │
│  Browser: Chrome persistent profile (port 9222)                      │
│  CAPTCHA: Turnstile (2captcha) · reCAPTCHA (vision LLM)             │
│  LLM: Groq API  llama-3.3-70b-versatile  (answers · CV tailor · cover letter)│
└──────────────────────────────┬───────────────────────────────────────┘
                               │
                          submitted
                               │
                               ▼
┌──────────────────────────────────────────────────────────────────────┐
│  EMAIL MONITOR                                                        │
│                                                                       │
│  Gmail History API ──► EmailMonitor.poll()                           │
│                               │                                      │
│               Job alert adapters (checked first)                     │
│               careerjunction_alert · executive_placements_alert      │
│               twine_alert · fiverr_alert · generic_alert (LLM)      │
│                 detect() → parse_all() → DiscoveryHandler            │
│                               │                                      │
│               link to application                                    │
│               (+app{id} tag · thread_id · unlinked)                 │
│                               │                                      │
│               EmailClassifier                                        │
│               (keyword heuristics → LLM fallback)                   │
│                               │                                      │
│           ┌───────────────────┼────────────────────┐                │
│           ▼                   ▼                     ▼                │
│   state transition       email_log           DiscordNotifier         │
│   interview_scheduled     (always)           (notable only)          │
│   assessment_sent                                                    │
│   offer_received                                                     │
│   rejected                                                           │
└──────────────────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────────────────┐
│  VCS MONITORS  (GitHub + GitLab)                                      │
│                                                                       │
│  GitHubMonitor / GitLabMonitor (BaseVCSMonitor)                      │
│    ↓ poll orgs for companies in DB (ETag incremental, 24h cadence)   │
│  Signal types → risk_signals[] on Company                            │
│    member added/removed · new tech repo/project · release published  │
│    confidence 0.65–0.85; source: "github" | "gitlab"                │
│                                                                       │
│  Credentials: github_token · gitlab_token (PAT, read_api scope)      │
└──────────────────────────────┬───────────────────────────────────────┘
                               │  high-confidence signals, no active job
                               ▼
┌──────────────────────────────────────────────────────────────────────┐
│  OUTREACH ENGINE                                                      │
│                                                                       │
│  Eligibility gates                                                   │
│    1. signal confidence ≥ 0.75                                       │
│    2. no qualifying job in DB for this company                       │
│    3. no outreach within cooldown_days (default 90)                  │
│                                                                       │
│  ContactLookupProvider  →  LLM drafts signal-anchored cold email     │
│  → review_queue (type: outreach_draft)                               │
│  → candidate approves → GmailClient.send_message()                  │
│  → synthetic job + application created (source="outreach")          │
│  → email monitor tracks reply thread automatically                   │
└──────────────────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────────────────┐
│  PLATFORMS                                                            │
│                                                                       │
│  OfferZenMonitor  — polls candidate dashboard state                  │
│    vacant → live (28d) → cooldown (14d) → auto-reapply              │
│    sends TA email via GmailClient on reapply                         │
└──────────────────────────────────────────────────────────────────────┘

┌──────────────────────────────────────────────────────────────────────┐
│  DASHBOARD  (cyberpunk dark theme)                                    │
│                                                                       │
│  Vue 3 + Vite  :5173  ◄──►  FastAPI  :8000  ◄──►  SQLite/WAL        │
│                                                                       │
│  ┌─────────────────────────────────────────────────────────────────┐ │
│  │  Vertical left sidebar nav (Rajdhani font, cyan/magenta palette) │ │
│  └─────────────────────────────────────────────────────────────────┘ │
│                                                                       │
│  Overview      KPIs (discovered · applied · response rate ·          │
│                  interviews · offers), weekly funnel trend bars,      │
│                  source breakdown, score distribution histogram,      │
│                  disqualifier hit-rate panel, daily digest (LLM)     │
│                                                                       │
│  Pipeline      Jobs table (filterable by source / ATS / score band / │
│                  role type) + Applications table (state badges,       │
│                  blocked queue, answer audit trail, tailored CV link, │
│                  approval / reject actions)                           │
│                                                                       │
│  Companies     Enrichment profiles — risk signals, Glassdoor rating, │
│                  GitHub/GitLab activity, layoff flag, funding stage   │
│                                                                       │
│  Orchestrator  Live run controls, stage progress, error log,         │
│                  per-source stats, ATS distribution panel            │
│                                                                       │
│  Review        Human-in-the-loop queue — outreach drafts,            │
│                  inbound reply drafts; approve / edit / reject        │
│                                                                       │
│  Profile       Candidate editor — roles, skills, salary floor,       │
│                  resume extract, portfolio CRUD, answer bank,         │
│                  search term regeneration                             │
│                                                                       │
│  Settings      Score weight sliders · application limits ·           │
│                  discovery source toggles · email alert toggles ·    │
│                  platform bid budgets · GitHub/GitLab/outreach       │
│                  toggles · data controls (backup + scoped delete)    │
└──────────────────────────────────────────────────────────────────────┘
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
store.set("gmail_client_id", "...")
store.set("gmail_client_secret", "...")
store.set("gmail_refresh_token", "...")
store.set("discord_webhook_url", "https://discord.com/api/webhooks/...")
store.set("github_token", "ghp_...")          # optional — VCS monitor
store.set("gitlab_token", "glpat-...")         # optional — VCS monitor
```

### Run

```bash
# Start the mock job board (needed for local dev)
uvicorn tools.mock_board.main:app --port 8889 --reload

# Run discovery
python -m envoy.discovery.run

# Dashboard API (systemd user service — auto-starts on login)
systemctl --user status envoy-dashboard
systemctl --user restart envoy-dashboard

# Frontend dev server
cd dashboard/frontend && npm run dev    # http://localhost:5173
```
