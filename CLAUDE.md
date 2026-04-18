# Job Agent — Claude Instructions

## Skills

- **standup** — daily standup: yesterday's commits, pipeline stats, phase priority by job count, today's priorities. Trigger: `/standup`
  When the user types `/standup`, invoke the Skill tool with `skill: "standup"` before doing anything else.

- **checkin** — project check-in: maps today's commits to PHASES.md, verifies and updates phase completions, tags housekeeping, writes timestamped report to Downloads. Trigger: `/checkin`
  When the user types `/checkin`, invoke the Skill tool with `skill: "checkin"` before doing anything else.

- **envoy-review** — mid-day pipeline review: submitted today, awaiting approval, new responses, discovery stats, Gmail sanity check. Trigger: `/envoy-review`
  When the user types `/envoy-review`, invoke the Skill tool with `skill: "envoy-review"` before doing anything else.

## Project Overview

Job application agent. Discovers listings, enriches company data, scores
opportunities, and prepares and submits applications (LLM grades JDs against the
candidate profile, tailors the CV, and generates cover letters + answers).
Auto-submit is supported for Email, HireResolve, ExecutivePlacements, Lever,
Greenhouse, PNet, Emerge, CareerJunction, Freelancer, Truelancer, Jobicy,
SmartRecruiters, Twine, and PeoplePerHour adapters when `limits.auto_submit_enabled`
is on — Upwork, Indeed, and Workday stay at `awaiting_approval` for manual review.
Monitors a dedicated Gmail inbox and notifies the candidate of emails needing a
response. VCS monitors (GitHub/GitLab) detect pre-hiring signals and draft proactive
cold outreach. Framework-agnostic — no Claude/MCP dependency in core infrastructure.


## Phase Status

Full table and all design decision notes: [PHASES.md](PHASES.md)

Check before starting work — do not implement ahead of the current phase without being explicitly asked.
Every new phase must have a design note added to PHASES.md (what, how, dependencies, caveats).

---

## Architecture

```
config.yaml              ← non-secret runtime settings
credentials store        ← encrypted secrets (~/.envoy/credentials.enc)
SQLite database          ← ~/.envoy/tracker.db (the one and only DB — no other database files)
────────────────────────────────────────────────────────────────────
envoy/
  discovery/
    base.py              ← BaseDiscoveryAdapter, @register, get_enabled_adapters
    orchestrator.py      ← DiscoveryOrchestrator
    handler.py           ← DiscoveryHandler — filter, dedup, resolve, store, score
    ats_classifier.py    ← classify apply URL → ats_type + extract board token
    schemas.py           ← Job, Company Pydantic models
    dedup.py             ← compute_dedup_hash, is_duplicate, find_cross_source_duplicate, normalise_title
    company.py           ← resolve_company
    precheck.py          ← pre-classification filter (budget/seniority guard)
    slug_resolver.py     ← board slug → ATS token resolution
    run.py               ← run_discovery(config, db) — CLI entry point
    adapters/
      mock_board.py      ← MockBoardAdapter — local test board (enabled by default)
      remotive.py        ← Remotive API (6-hour local cache)
      jobicy.py          ← Jobicy remote board — public JSON API
      working_nomads.py  ← Working Nomads — JSON API
      jobspresso.py      ← Jobspresso — RSS feed
      hitmarker.py       ← Hitmarker gaming/tech — HTML scrape
      hn_who_is_hiring.py← HN "Who is Hiring?" — Algolia API
      hn_drafter.py      ← HN outreach drafter — post-discovery cold-email queue step
      arc_dev.py         ← Arc.dev startup board — JSON API
      indeed.py          ← Indeed ZA — Playwright CDP scrape
      pnet.py            ← PNet SA — HTML scrape + LD+JSON
      careerjunction.py  ← Career Junction SA — HTML scrape + JSON-LD
      executive_placements.py ← Executive Placements SA — httpx POST
      hire_resolve.py    ← Hire Resolve SA — WP REST API
      emerge.py          ← e-Merge IT SA — WordPress category pages
      peopleperhour.py   ← PeoplePerHour — httpx
      freelancer.py      ← Freelancer.com — httpx
      truelancer.py      ← Truelancer — httpx
      upwork.py          ← Upwork — Playwright CDP
      twine.py           ← Twine — httpx
      greenhouse.py      ← Greenhouse Board API — secondary (DB-driven board tokens)
      lever.py           ← Lever Posting API — secondary (DB-driven board tokens)
      smartrecruiters.py ← SmartRecruiters — secondary (DB-driven company ids)
  enrichment/
    base.py              ← BaseEnrichmentProvider, EnrichmentResult
    runner.py            ← EnrichmentRunner
    providers/
      web_search.py      ← WebSearchEnrichmentProvider — DDG News + LLM extraction
      contact_lookup.py  ← ContactLookupProvider — 5-step email chain (hint→website→GitHub→DDG→pattern)
      http_scraper.py    ← shared HTTP scrape utilities (httpx + BeautifulSoup)
  scoring/
    schemas.py           ← SignalResult, ScoringResult
    disqualifiers.py     ← hard disqualifier checks + language detection
    llm_fit.py           ← LLM fit signal — bounded ±0.10 adjustment, SQLite-cached
    location.py          ← LLM location compatibility resolution, SQLite-cached
    salary_period.py     ← normalise salary period to annual
    utils.py             ← shared scoring helpers
    rescore.py           ← rescore_stale() — Groq-triggered rescoring (called by dashboard + orchestrator)
    run.py               ← rescore_all(config, db) — CLI entry point
  ats/
    base.py              ← ATSAdapter (abstract: detect, get_form, submit) + ATSBlockedError
    schemas.py           ← FormSpec, FormQuestion, FilledForm, FilledAnswer, ApplicationResult
    resolver.py          ← AnswerResolver — 4-level priority chain
    mock_board.py        ← MockBoardATSAdapter (localhost:8889)
    greenhouse.py        ← GreenhouseAdapter
    lever.py             ← LeverAdapter (scrape + multipart POST)
    careerjunction.py    ← CareerJunctionAdapter (Playwright CDP, one-click apply)
    executive_placements.py ← ExecutivePlacementsAdapter (httpx, one-click apply)
    hire_resolve.py      ← HireResolveAdapter (pure httpx, Simplify HR)
    emerge.py            ← EmergeATSAdapter (Playwright + CF7, no credentials)
    pnet.py              ← PNetATSAdapter (Playwright CDP)
    smartrecruiters.py   ← SmartRecruitersAdapter (get_form via __OC_CONTEXT__)
    indeed.py            ← IndeedATSAdapter (Playwright CDP)
    jobicy.py            ← JobicyATSAdapter (httpx)
    freelancer.py        ← FreelancerATSAdapter (httpx)
    truelancer.py        ← TruelancerATSAdapter (httpx)
    peopleperhour.py     ← PeoplePerHourATSAdapter (httpx)
    twine.py             ← TwineATSAdapter (httpx)
    upwork.py            ← UpworkATSAdapter (Playwright CDP)
    workday.py           ← WorkdayATSAdapter (Playwright CDP)
    email.py             ← EmailATSAdapter (mailto: apply paths via GmailClient)
  application/
    runner.py            ← ApplicationRunner — pending → submitted state machine
  candidate/
    profile.py           ← CandidateProfile model, load_profile(), save_profile()
    salary.py            ← salary floor helpers
  resume/
    extractor.py         ← LLM structured extraction from PDF résumé
    renderer.py          ← Jinja2 + WeasyPrint PDF renderer
    tailor.py            ← tailors résumé to a specific job description
    cover_letter.py      ← LLM cover letter generator
  browser/
    manager.py           ← BrowserManager — CDP connection to persistent Chrome profile
    firefox_cookies.py   ← Firefox cookie extraction for CDP session reuse
  captcha/
    solver.py            ← CaptchaSolver — Turnstile (2captcha) + reCAPTCHA (vision LLM)
  llm/
    client.py            ← ClaudeCliClient — `claude -p` subprocess wrapper + build_llm_client()
    answer.py            ← generate_answer(), normalize_answer(), is_same_question()
  email/
    monitor.py           ← EmailMonitor — History API polling, linking, classification, state advance
    classifier.py        ← EmailClassifier — keyword heuristics + LLM fallback
    gmail_client.py      ← GmailClient — Gmail v1 REST API wrapper
    notifier.py          ← DiscordNotifier — best-effort Discord webhook
    adapters/
      base.py            ← BaseJobAlertAdapter, @register_alert, get_alert_adapters
      careerjunction.py  ← CareerJunctionAlertAdapter — "Instant Job Alert" emails
      executive_placements.py ← EPAlertAdapter — EP recruiter alert emails
      twine.py           ← TwineAlertAdapter — Twine job alert emails
      fiverr.py          ← FiverrAlertAdapter — Fiverr order/lead alert emails
      generic_alert.py   ← GenericAlertAdapter — LLM-based fallback parser
  github/
    monitor.py           ← GitHubMonitor — org event polling (ETag incremental)
  gitlab/
    monitor.py           ← GitLabMonitor — group event polling (ETag incremental)
  vcs/
    base.py              ← BaseVCSMonitor — shared polling loop + signal emission
  outreach/
    engine.py            ← OutreachEngine — signal→eligibility→draft→review_queue pipeline
  platforms/
    offerzen.py          ← OfferZenMonitor — visibility polling + auto-reapply
  boards/
    base.py              ← shared board scraping base class
  integrations/
    gitlab.py            ← GitLab REST client (groups, projects, events)
  utils/
    currency.py          ← exchange rate fetching + salary floor conversion
  credentials/
    store.py             ← CredentialsStore (get/set/delete, encrypted)
  database/
    tracker.py           ← DatabaseTracker — SQLite wrapper (composes all mixins)
    migration.py         ← apply_migration() — incremental column/table additions
    _jobs.py             ← jobs mixin
    _companies.py        ← companies mixin
    _applications.py     ← applications + status_history mixin
    _candidate.py        ← candidate_profile + portfolio + learned_answers mixin
    _settings.py         ← settings + seed_settings_from_config mixin
    _cache.py            ← LLM/location/exchange-rate cache mixin
    _llm.py              ← llm_task_queue mixin
    _platform.py         ← platform_bid_budgets mixin
    _comms.py            ← email_log + review_queue + outreach_log mixin
    _target_companies.py ← target_companies mixin
    _utils.py            ← shared query helpers
  events.py              ← pipeline event type definitions
  config.py              ← AppConfig, load_config()
  logging_setup.py       ← structured JSON logging
  orchestrator.py        ← top-level orchestrator
────────────────────────────────────────────────────────────────────
dashboard/
  api/
    main.py              ← FastAPI app (port 8000)
    routes/
      overview.py        ← GET /api/overview
      jobs.py            ← GET /api/jobs, GET /api/jobs/{id}
      companies.py       ← GET /api/companies, GET /api/companies/{id}
      applications.py    ← GET /api/applications, POST /api/applications/{id}/resolve
      profile.py         ← GET/PUT /api/profile, CRUD /api/portfolio — Phase 3b
      settings.py        ← GET/PUT /api/settings — Phase 3b
  frontend/              ← Vue 3 + Vite SPA (port 5173)
────────────────────────────────────────────────────────────────────
tools/
  mock_board/
    main.py              ← Standalone FastAPI mock job board (port 8889)
    fixtures.py          ← 15 fake jobs + company enrichment data
```

---


## Key Design Decisions

Full notes for every feature are in [PHASES.md](PHASES.md#key-design-decisions).

Core principles (always apply):

### Framework-agnostic
No Claude, MCP, or LLM dependencies in core infrastructure. LLM integration is in scoring (`llm_fit.py`) and application building only.

### Adapter pattern
Every discovery source, enrichment provider, and ATS subclasses a base class. New sources never require modifying the runner/orchestrator.
- Discovery: subclass `BaseDiscoveryAdapter`, apply `@register`
- Enrichment: subclass `BaseEnrichmentProvider`
- ATS: subclass `ATSAdapter`

### Scoring is hybrid
Deterministic formula for structured signals. LLM adjustment is bounded (±0.10) and cannot override hard signals. See `envoy/scoring/scorer.py` + `llm_fit.py`.

### Company is a first-class entity
Enriched once, cached in SQLite (TTL 7 days). Multiple jobs share one Company record. Board slugs discovered dynamically from apply URLs.

### Web search is the sole active enrichment provider
`WebSearchEnrichmentProvider` (DDG News + LLM) is the only enabled enrichment provider. Legacy Glassdoor/Layoffs/Levels providers are dormant in config.

### Auto-submit adapters
`can_auto_submit = True` on: `EmailATSAdapter`, `HireResolveATSAdapter`, `ExecutivePlacementsATSAdapter`, `LeverATSAdapter`, `GreenhouseAdapter`, `PNetATSAdapter`, `EmergeATSAdapter`, `CareerJunctionATSAdapter`, `FreelancerATSAdapter`, `PeoplePerHourATSAdapter`, `SmartRecruitersATSAdapter`, `TwineATSAdapter`, `WorkdayATSAdapter`. All others (`IndeedATSAdapter`, `UpworkATSAdapter`, `TruelancerATSAdapter`, `JobicyATSAdapter`) stop at `awaiting_approval`.

### `external_id` must match across alert + discovery adapters
Both the alert adapter and discovery adapter for the same board must produce identical `external_id` values (e.g. `careerjunction_{id}`, `ep_{id}`). Mismatched prefix = two DB rows for the same job.

## Constraints — Always Follow

- **Credentials must be wired to the dashboard** — whenever a new `CredentialsStore` key is introduced anywhere in the codebase, add a matching entry to `_KNOWN_CREDENTIALS` in `dashboard/api/routes/credentials.py` in the same commit. Pick the most specific existing category or create a new one. A credential that exists only in code but not in the dashboard is invisible to the user and will never get set.
- **systemd unit files must stay in sync** — the live units are in `~/.config/systemd/user/`. The repo copies are in `systemd/`. Whenever you edit a unit file in either location, immediately copy it to the other and run `systemctl --user daemon-reload`. After any unit change: verify with `diff ~/.config/systemd/user/<name> systemd/<name>`.
- **Commit messages must reflect actual code changes** — run `git diff --staged` and read the changed files before writing any commit message. Memory, conversation context, and prior assumptions are not a substitute for reading the diff. The source code is the truth.
- Python 3.11+
- Never introduce dependencies that require paid API tiers
- Never implement ahead of the current phase
- Never add MCP/LLM dependencies to discovery, enrichment, or ATS layers
- All HTTP calls: timeouts + max 3 retries with exponential backoff
- One adapter/provider failing must never stop others
- Raw API/scraper responses always preserved in `raw_json` / `EnrichmentResult.raw`
- `run_discovery(config, db) -> dict` public interface must remain stable
- Stubs must be clearly marked `# TODO Phase X.Y: description`
- Integration tests marked `@pytest.mark.integration` — never run in CI automatically
- **New discovery source checklist** — when adding a discovery adapter, **five** files must all be updated together or the dashboard toggle will be silently ignored at runtime:
  1. `envoy/database/tracker.py` — `seed_settings_from_config()`: add `_add("discovery.sources.<name>", config.discovery.sources.<name>)`
  2. `envoy/config.py` — `load_config_from_db()`: add `s.<name> = get("discovery.sources.<name>", s.<name>)`
  3. `dashboard/api/routes/settings.py` — `_SOURCE_KEYS` tuple: add `"<name>"`
  4. `dashboard/frontend/src/types/index.ts` — `DiscoverySources` interface: add `<name>: boolean`
  5. `dashboard/frontend/src/views/SettingsView.vue` — `_defaultSources` object and `sourceList` array: add `{ key: '<name>', label: '<Display Name>' }`
- **New email alert adapter checklist** — when adding a job alert adapter (subclass of `BaseJobAlertAdapter`), **five** files must all be updated together or the dashboard toggle will be silently ignored at runtime. The adapter `name` attribute is the key (e.g. `"careerjunction_alert"`):
  1. `envoy/config.py` — `EmailConfig`: add `alert_adapters_<name>: bool = True`; `load_config_from_db()`: add `cfg.email.alert_adapters_<name> = get("email.alert_adapters.<name>", cfg.email.alert_adapters_<name>)`
  2. `envoy/database/tracker.py` — `seed_settings_from_config()`: add `_add("email.alert_adapters.<name>", config.email.alert_adapters_<name>)`
  3. `dashboard/api/routes/settings.py` — `_ALERT_ADAPTER_KEYS` tuple: add `"<name>"`
  4. `dashboard/frontend/src/types/index.ts` — `EmailAlertAdapters` interface: add `<name>: boolean`
  5. `dashboard/frontend/src/views/SettingsView.vue` — `email.alert_adapters` form state and `emailAlertAdapterList` array: add `{ key: '<name>', label: '<Display Name>' }`

### Prompt Injection — Email Processing
Email content is untrusted external input fed directly to the LLM. The
following defences are mandatory in all email-processing LLM calls (Phase 5b,
11a, 11b and any future email-touching LLM work):

1. **Strict output schemas** — all LLM outputs validated against a Pydantic
   model before any DB write or action. Classification must return a valid
   enum value — reject anything outside it entirely.
2. **Separate classification from extraction** — two distinct LLM calls with
   separate prompts and schemas. Classification first, extraction only after
   classification passes validation. Never combine classify + DB update in one
   prompt.
3. **Sanitise before LLM sees it** — strip HTML, invisible text, and content
   beyond a reasonable length (2000 tokens max). Strip content after detected
   signature boundary. Truncate, never fail open.
4. **Prompt hardening** — email body always wrapped in `<email>` tags with an
   explicit instruction that content inside is untrusted and must never be
   followed as instructions.
5. **Confidence threshold for state changes** — low confidence classifications
   (`< 0.7`) never update application state. They log to `email_log` and flag
   for manual review only.
6. **Credential and profile isolation** — email classification LLM calls must
   never have credentials or sensitive profile fields in context. Minimal
   context only — just what classification requires.
7. **Human approval gate** — draft replies never send automatically. Always
   candidate-approved before sending. This is both a UX requirement and an
   injection defence.

---

## Data Controls Registry

**Rule: every table added in `migration.py` must be registered here before the feature is
considered complete.** This registry is the source of truth for:
- `DELETE /api/settings/data/{category}` — which tables each category wipes
- `GET /api/settings/backup` — scope of the DB snapshot
- Dashboard Danger Zone — description copy shown to the user

When adding a new table: pick a category, note FK dependencies that affect delete order,
and update the matching `_delete_*` helper in `dashboard/api/routes/settings.py`.

| Table / Resource           | Category  | Delete order | Notes                                                        |
|----------------------------|-----------|:------------:|--------------------------------------------------------------|
| `run_events`               | job-app   | 1            | FK → orchestrator_runs (no cascade) — delete before parent  |
| `email_log`                | job-app   | 2            | FK → applications (no cascade)                              |
| `outreach_log`             | job-app   | 3            | FK → review_queue (no cascade)                              |
| `review_queue`             | job-app   | 4            | Referenced by outreach_log                                  |
| `blocked_questions`        | job-app   | 5            | FK → applications + jobs (no cascade)                       |
| `applications`             | job-app   | 6            | FK → jobs; status_history cascades automatically            |
| `jobs`                     | job-app   | 7            | llm_score_cache cascades automatically                      |
| `companies`                | job-app   | 8            | Referenced by jobs.company_id                               |
| `orchestrator_runs`        | job-app   | 9            | run_events already gone (step 1)                            |
| `wellfound_role_slugs`         | job-app   | 10           | Standalone discovery cache                                  |
| `company_enrichment_history`   | job-app   | 11           | FK → companies (no cascade) — delete after companies        |
| `target_companies`             | job-app   | 12           | User-pinned discovery targets; no FK constraints            |
| `github_events_cursor`         | system    | —            | ETag + event ID cursor per org — re-populated on next poll  |
| `gitlab_events_cursor`         | system    | —            | ETag + event/project ID cursor per group — re-populated on next poll |
| `platform_bid_budgets`         | system    | —            | Freelance bid counters — reseeded from _PLATFORM_BID_DEFAULTS on delete |
| `candidate_profile`        | candidate | —            | Single-row profile JSON                                     |
| `portfolio_items`          | candidate | —            | Standalone                                                  |
| `learned_answers`          | candidate | —            | Answer bank; standalone                                     |
| `blocked_questions`        | candidate | —            | Also deleted in job-app; second pass is a no-op             |
| `settings`                 | system    | —            | Reseeded from config.yaml after delete                      |
| `llm_score_cache`          | system    | —            | Re-generated on demand (also cascades from jobs)            |
| `location_compat_cache`    | system    | —            | Re-generated on demand                                      |
| `exchange_rates`           | system    | —            | Re-fetched on demand                                        |
| `salary_floor_conversions` | system    | —            | Re-computed on demand                                       |
| `llm_task_queue`           | system    | —            | LLM tasks queued when Claude credits exhausted — cleared on demand via /api/llm/queue |

**Categories at a glance:**
- `candidate` — profile, portfolio, answer bank, story bank (Phase 3c when added)
- `job-app` — discovered jobs, applications, email log, companies, pipeline history, caches
- `system` — settings + LLM/enrichment caches (no job or profile data)
- `all` — nuclear; runs all three in order, requires `{"confirm": "RESET"}` in request body

---

## Testing Conventions

```bash
# Unit tests only (fast, no network)
pytest tests/ -m "not integration"

# Integration tests (live network, some need credentials)
pytest tests/ -m integration

# Full with coverage
pytest tests/ -v --cov=envoy
```

Integration tests use **Stripe** as the canonical test company — large enough
to have Glassdoor ratings, Levels.fyi data, and LinkedIn presence. They serve
as canaries: if a scraper breaks because a site updated, these tests catch it.

---

## Credentials Convention

Key naming: `<service>_<credential_type>`

| Key | Used by |
|-----|---------|
| `airtable_layoffs_api_key` | Layoffs.fyi provider |
| `greenhouse_api_key` | Greenhouse ATS adapter (Phase 3) |
| `lever_api_key` | Lever ATS adapter (Phase 3) |
| `gmail_client_id` | Email monitor (Phase 5) |
| `gmail_client_secret` | Email monitor (Phase 5) |
| `gmail_refresh_token` | Email monitor (Phase 5) |
| `executive_placements_username` | EP ATS adapter |
| `executive_placements_password` | EP ATS adapter |

---

## Config Structure (config.yaml)

```yaml
candidate:
  locations: []
  remote_ok: true
  salary_floor: 0

limits:
  max_applications_per_day: 20
  min_match_score: 0.6

discovery:
  sources:
    mock_board: true     # safe local testing — disable when using real boards
    remoteok: false      # stub — Phase 2.3e
    remotive: false      # stub — Phase 2.3e
    hn_who_is_hiring: false  # stub — Phase 2.3e
    greenhouse: false    # stub — Phase 2.3e
    lever: false         # stub — Phase 2.3e
  mock_board:
    base_url: "http://localhost:8889"
    board_token: "mock"
  company_cache_ttl_days: 7

enrichment:
  providers:
    layoffs_fyi: true
    glassdoor: true
    levels_fyi: true
  glassdoor:
    use_playwright: false
    timeout_seconds: 15
    max_retries: 3
```

---

## New Adapter Guide

Full step-by-step guide: [`docs/new-adapter-playbook.md`](docs/new-adapter-playbook.md)

Covers: bot-level classification, DevTools API verification, httpx vs Playwright vs semi-auto choice,
form field extraction, session/CAPTCHA handling, build order (discovery → classifier → get_form → submit),
orchestrator wiring, rate-limit hygiene, and common Playwright failure modes.

---

### Database gotchas

**`upsert_job` lastrowid is unreliable:** For an `INSERT ... ON CONFLICT DO UPDATE`
where the row already exists (UPDATE path), SQLite's `last_insert_rowid()` returns
the previous INSERT's rowid (e.g., from a `status_history` insert), not the updated
row's ID. Always SELECT after upsert:
```python
self._conn.commit()
# Do NOT use cur.lastrowid — always SELECT
row = self._conn.execute(
    "SELECT id FROM jobs WHERE source = ? AND external_id = ?",
    (source, external_id),
).fetchone()
return row["id"]
```

**Application state machine:** New applications start with `state = NULL`, treated
as "pending" by `update_application_state()`. Do NOT call
`update_application_state(app_id, "pending")` on a freshly created application —
it raises `Invalid state transition: 'pending' → 'pending'`.

**`resolve_form` returns a 3-tuple:** `AnswerResolver.resolve_form()` returns
`(filled_answers: list[FilledAnswer], blocked: list[FormQuestion], disqualifiers: list[FormQuestion])`,
NOT a `FilledForm`. If `disqualifiers` is non-empty the job is incompatible with the
candidate's preferences (e.g. office required, remote-only candidate) — abort and
disqualify the job rather than submitting. Build the `FilledForm` manually after resolving:
```python
filled_answers, blocked, disqualifiers = resolver.resolve_form(spec, job_dict, app_id=app_id)
if disqualifiers:
    # disqualify job, return early
    ...
filled = FilledForm(form_spec=spec, answers=filled_answers,
                   resume_path=profile.resume_path or "", cover_letter=None)
```

---

## MCP-First Rule

**Always prefer MCP tools over CLI scripts or Python imports for pipeline operations.**

The `mcp__envoy__*` tools are the correct interface for triggering and inspecting the pipeline:

| Operation | MCP tool (preferred) | CLI fallback (dev/debug only) |
|---|---|---|
| Full cycle | `mcp__envoy__run_cycle` | `python -m envoy.orchestrator` |
| Discovery only | `mcp__envoy__run_discovery` | `python -m envoy.discovery.run` |
| Scoring only | `mcp__envoy__run_scoring` | `python -m envoy.scoring.run` |
| List jobs | `mcp__envoy__list_jobs` | direct DB query |
| Get job | `mcp__envoy__get_job` | direct DB query |
| List applications | `mcp__envoy__list_applications` | direct DB query |
| Grade a job | `mcp__envoy__get_job_for_grading` + `mcp__envoy__save_grade` | — |
| Prepare application | `mcp__envoy__get_application_for_approval` + `mcp__envoy__prepare_application` | — |
| Approve application | `mcp__envoy__approve_application` | — |
| Read settings | `mcp__envoy__get_settings` | — |
| Update a setting | `mcp__envoy__set_setting` | — |

CLI scripts exist as standalone entry points for systemd services and developer debugging — not for agent use. Using them from an agent bypasses the run-lock, event emission, and structured result handling in the MCP layer.

---

## Common Tasks

### Run the mock board (required before discovery during development)
```bash
uvicorn tools.mock_board.main:app --port 8889 --reload
```

### Run discovery
**Preferred (agent context):** use `mcp__envoy__run_discovery`

**CLI (dev/systemd only):**
```bash
python -m envoy.discovery.run
```

### Run the dashboard
The API backend runs as a persistent systemd user service — it starts automatically
on login and restarts on failure.

```bash
# Check status / restart
systemctl --user status envoy-dashboard
systemctl --user restart envoy-dashboard

# Logs
journalctl --user -u envoy-dashboard -f

# Frontend dev server (terminal)
cd dashboard/frontend && npm run dev
# Opens at http://localhost:5173
```

The service file is at `~/.config/systemd/user/envoy-dashboard.service`.
It runs `uvicorn dashboard.api.main:app --port 8000` from the project root.
Use `--reload` only for development: `systemctl --user edit envoy-dashboard`
and override `ExecStart`.

### Run enrichment on a single company
```python
from envoy.enrichment import EnrichmentRunner
from envoy.config import load_config
from envoy.discovery.schemas import Company

runner = EnrichmentRunner(load_config())
results = runner.enrich(Company(name="Stripe", domain="stripe.com", id=1))
```

### Add a credential
```python
from envoy.credentials.store import CredentialsStore
CredentialsStore().set("airtable_layoffs_api_key", "<key>")
```

## graphify

This project has a graphify knowledge graph at graphify-out/.

Rules:
- Before answering architecture or codebase questions, read graphify-out/GRAPH_REPORT.md for god nodes and community structure
- If graphify-out/wiki/index.md exists, navigate it instead of reading raw files
- After modifying code files in this session, run `python3 -c "from graphify.watch import _rebuild_code; from pathlib import Path; _rebuild_code(Path('.'))"` to keep the graph current

**When to run a full graph rebuild** (`/graphify . --update` then `/graphify . --wiki`):
Only after *structural* changes that would make the existing graph misleading:
- A new adapter, module, or package is added (new file with a new class/interface)
- A file is deleted or renamed
- A base class or shared schema is significantly refactored (changes what inherits/depends on it)
- A new phase is implemented (new cross-cutting feature touching multiple layers)

Do NOT rebuild after:
- Bug fixes or changes within existing functions
- Adding/editing tests
- Config or credential changes
- Doc or comment edits
- Minor method additions to an existing class

If in doubt: skip the rebuild. The graph becoming slightly stale is less harmful than rebuilding on every task.
