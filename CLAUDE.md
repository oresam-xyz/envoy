# Job Agent — Claude Instructions

## Project Overview

Job application agent. Discovers listings, enriches company data, scores
opportunities, and prepares and submits applications (LLM grades JDs against the
candidate profile, tailors the CV, and generates cover letters + answers).
Auto-submit is supported for Email, HireResolve, ExecutivePlacements, and Lever
adapters when `limits.auto_submit_enabled` is on — all other adapters stay at
`awaiting_approval` for manual review. Monitors a dedicated inbox and notifies
the candidate of emails needing a response. Framework-agnostic — no Claude/MCP
dependency in core infrastructure.

## Current Phase Status

| Phase | Description                          | Status      | Priority |
|-------|--------------------------------------|-------------|----------|
| 1     | Scaffolding                          | Complete    | —        |
| 2.1   | Discovery Infrastructure             | Complete    | —        |
| 2.2a  | Company Enrichment Providers         | Complete    | —        |
| 2.2a.1| Glassdoor SA enrichment scraper      | Complete    | —        |
| 2.2a.2| Web Search Enrichment (DDG + LLM)    | Complete    | —        |
| 2.2b  | Company Scoring Engine               | Complete    | —        |
| 2.2b.1| Ghosting Signal + Disqualifier       | Pending     | Normal   |
| 2.2b.2| Contract Role Scoring                | Complete    | —        |
| 2.2c  | Company Enrichment History           | Complete    | —        |
| 2.3   | Discovery Adapters                   | Complete    | —        |
| 2.3f  | Contract Role Classification at Discovery | Complete | —      |
| 2.3e  | Remaining job board adapters         | Complete    | —        |
| 2.3b  | Multithreaded Discovery + SQLite WAL | Complete    | —        |
| 2.3d  | Glassdoor SA support in JobSpy       | Removed     | —        |
| 2.4   | RAG Search — Vector Embeddings       | Pending     | Normal   |
| 2.4a  | RAG — Daily Digest Report (Overview) | Pending     | Normal   |
| 3     | ATS Adapter Layer                    | Complete    | —        |
| 3c    | Interview Prep Kit (LLM)             | Pending     | Normal   |
| 3d    | ATS Block Detection + Dashboard Retry | Pending    | Normal   |
| 3e    | Workday ATS Adapter                  | Complete    | —        |
| 3a    | ATS Dashboard (Vue 3 + FastAPI)      | Complete    | —        |
| 3b    | Dashboard Settings (weights, prefs)  | Complete    | —        |
| 4     | Application Flow (core)              | Complete    | —        |
| 4a    | Candidate Profile & Portfolio        | Complete    | —        |
| 4a.1  | LLM Context Audit + Server Provision | Complete    | —        |
| 4a.2  | JD Truncation Cap (10K tokens)       | Pending     | Normal   |
| 4g    | Manual Approve Mode                  | Complete    | —        |
| 4h    | Auto-Submit (Email, HR, EP, Lever)   | Complete    | —        |
| 4b    | Real-time Company Signals            | Pending     | Normal   |
| 4c    | LLM Application Builder              | Complete    | —        |
| 4d    | LLM Infrastructure (Ollama + Qwen)   | Complete    | —        |
| 4e    | Application Submission Audit Log     | Complete    | —        |
| 4f    | Phone Number Format Normalisation    | Pending     | Normal   |
| 5a    | Email Monitor — Gmail Infrastructure | Complete    | —        |
| 5b    | Email Monitor — Classification + Linking | Complete | —        |
| 5c    | Email Monitor — Dashboard Integration | Complete   | —        |
| 5d    | Interview Scheduling — Calendar Conflict Check | Pending | Low   |
| 5e    | Email Monitor — Job Alert Adapter Pattern | Complete | —     |
| 6     | Orchestration                        | Complete    | —        |
| 6a    | Dashboard — cyberpunk dark theme     | Complete    | —        |
| 7a    | Monitoring — Funnel Metrics + Time Axis | Complete | —        |
| 7b    | Monitoring — Segmented Metrics       | Complete    | —        |
| 7c    | Monitoring — Answer Quality Analysis | Pending     | Normal   |
| 7d    | Monitoring — Ghosting Analytics      | Pending     | Normal   |
| 7e    | Monitoring — Interview + Offer Conversion | Pending | Normal   |
| 7e.1  | Interview Priority Scoring           | Pending     | Low      |
| 7f    | Monitoring — Profile Gap Analysis    | Pending     | Normal   |
| 7f.1  | Gap — Salary Floor vs. Market        | Pending     | Low      |
| 7f.2  | Gap — Title Mismatch                 | Pending     | Low      |
| 7f.3  | Gap — Location/Remote Mismatch       | Pending     | Low      |
| 7f.4  | Market — ATS Distribution            | Complete    | —        |
| 7f.5  | Market — Posting Velocity by Company | Pending     | Low      |
| 7f.6  | Market — Score Distribution of Discovered Jobs | Complete | —  |
| 7f.7  | Scoring — Disqualifier Hit Rate      | Complete    | —        |
| 7f.8  | Scoring — Score Band vs. Application Rate | Complete | —      |
| 8     | Proactive Outreach                   | Complete    | —        |
| 11a   | Inbound Outreach — Detection + Classification | Pending | Normal |
| 11b   | Inbound Outreach — Draft Reply Generation | Pending | Normal  |
| 11c   | Inbound Outreach — Agency Entity + Enrichment | Pending | Normal |
| 11d   | Inbound Outreach — Agency Intelligence | Pending   | Low      |
| 9     | Self-Improvement (LLM Feedback Loop) | Pending     | Low      |
| 10a   | Application Timing Optimisation      | Pending     | Low      |
| 10b   | Cover Letter Generation              | Complete    | —        |
| 10c   | Referral Detection                   | Pending     | Low      |
| 10d   | Rejection Pattern Analysis           | Pending     | Low      |
| 10e   | Company Blacklist / Whitelist        | Pending     | Low      |
| 10f   | Application Pacing + Rate Limiting   | Pending     | Medium   |
| 10g   | Cross-Source Duplicate Role Detection | Complete   | —        |
| 10h   | Offer Comparison Dashboard           | Pending     | Low      |
| 10i   | Stale Listing Detection              | Pending     | Low      |
| 10j   | Follow-up Automation (ack thread)    | Pending     | Low      |
| RQ    | Review Queue — Human-in-the-loop UI  | Complete    | —        |
| GH    | GitHub Org Monitor — Pre-hiring Signals | Complete | —        |
| GL    | GitLab Org Monitor — Pre-hiring Signals | Complete | —        |
| OZ    | OfferZen Visibility Monitor          | Complete    | —        |
| PPH   | PeoplePerHour Discovery + Proposals  | Complete    | —        |
| WF    | Wellfound Discovery Adapter          | Complete    | —        |
| FL    | Freelancer.com Discovery + ATS Adapter | Complete  | —        |
| TW    | Twine.net Discovery + ATS Adapter      | Complete  | —        |
| TL    | Truelancer Discovery + ATS Adapter     | Complete  | —        |
| UP    | Upwork Discovery + ATS Adapter         | Complete  | —        |
| DC    | Data Controls — Backup + Delete      | Complete    | —        |
| HM    | Hitmarker Discovery Adapter          | Complete    | —        |

Always check this table before starting work. Do not implement ahead of the
current phase without being explicitly asked.

Every phase and subtask added to this table must have a corresponding short
design note in the Key Design Decisions section. Notes must capture: what it
does, how it works, key dependencies, and any important caveats. This ensures
context from planning discussions is never lost.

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
    run.py               ← run_discovery(config, db) — CLI entry point
    adapters/
      mock_board.py      ← MockBoardAdapter — local test board (enabled by default)
      remoteok.py        ← RemoteOK public JSON API
      remotive.py        ← Remotive API (6-hour local cache)
      greenhouse.py      ← Greenhouse Board API — secondary (DB-driven board tokens)
      lever.py           ← Lever Posting API — secondary (DB-driven board tokens)
      smartrecruiters.py ← SmartRecruiters — secondary (DB-driven company ids)
      pnet.py            ← PNet SA — HTML scrape + LD+JSON (Level 1)
      careerjunction.py  ← Career Junction SA — HTML scrape + JSON-LD (Level 1)
      executive_placements.py ← Executive Placements SA — httpx POST (Level 1)
      hire_resolve.py    ← Hire Resolve SA — WP REST API (Level 1)
      emerge.py          ← e-Merge IT SA — WordPress category pages (Level 1)
      hn_who_is_hiring.py← HN "Who is Hiring?" — Algolia API (Level 1)
      wellfound.py       ← Wellfound startups — Playwright + ContactLookupProvider (Level 2)
  enrichment/
    base.py              ← BaseEnrichmentProvider, EnrichmentResult
    runner.py            ← EnrichmentRunner
    providers/
      airtable.py        ← Layoffs.fyi via Airtable API
      glassdoor.py       ← HTTP scraper (httpx + BeautifulSoup, Playwright fallback)
      levels.py          ← Levels.fyi internal API
  scoring/
    scorer.py            ← JobScorer — deterministic signals + disqualifiers
    schemas.py           ← SignalResult, ScoringResult
    run.py               ← rescore_all(config, db) — CLI entry point
    llm_fit.py           ← LLM fit signal — bounded ±0.10 adjustment, SQLite-cached
    location.py          ← LLM location compatibility resolution, SQLite-cached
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
    smartrecruiters.py   ← SmartRecruitersAdapter (get_form via __OC_CONTEXT__; submit TODO)
    email.py             ← EmailATSAdapter (mailto: apply paths via GmailClient)
  application/
    runner.py            ← ApplicationRunner — pending → submitted state machine
  candidate/
    profile.py           ← CandidateProfile model, load_profile(), save_profile()
  resume/
    extractor.py         ← LLM structured extraction from PDF résumé
    renderer.py          ← Jinja2 + WeasyPrint PDF renderer
    tailor.py            ← tailors résumé to a specific job description
    cover_letter.py      ← LLM cover letter generator
  browser/
    manager.py           ← BrowserManager — CDP connection to persistent Chrome profile
  captcha/
    solver.py            ← CaptchaSolver — Turnstile (2captcha) + reCAPTCHA (vision LLM)
  llm/
    client.py            ← LLMClient — Ollama /api/generate wrapper
    answer.py            ← generate_answer(), normalize_answer(), is_same_question()
  email/
    monitor.py           ← EmailMonitor — History API polling, linking, classification, state advance
    classifier.py        ← EmailClassifier — keyword heuristics + LLM fallback
    gmail_client.py      ← GmailClient — Gmail v1 REST API wrapper
    notifier.py          ← DiscordNotifier — best-effort Discord webhook
    adapters/
      base.py            ← BaseJobAlertAdapter, @register_alert, get_alert_adapters
      careerjunction.py  ← CareerJunctionAlertAdapter — "Instant Job Alert" emails
  platforms/
    offerzen.py          ← OfferZenMonitor — visibility polling + auto-reapply
  utils/
    currency.py          ← exchange rate fetching + salary floor conversion
  credentials/
    store.py             ← CredentialsStore (get/set/delete, encrypted)
  database/
    tracker.py           ← DatabaseTracker (SQLite wrapper)
    migration.py         ← apply_migration() — incremental column/table additions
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

### Framework-agnostic
No Claude, MCP, or LLM dependencies in core infrastructure. MCP servers are
optional future adapters. LLM integration arrives in Phase 6 (orchestration)
and Phase 2.2b (scoring). Do not introduce LLM calls before those phases.

### Adapter pattern
Every discovery source, enrichment provider, and ATS is a subclass of a base
class. Adding a new one never requires modifying the runner/orchestrator.
- Discovery: subclass `BaseDiscoveryAdapter`, apply `@register`
- Enrichment: subclass `BaseEnrichmentProvider` (or `HttpScraperProvider` / `AirtableProvider`)
- ATS: subclass `ATSAdapter`

### Three-layer discovery (Phase 2.3 target)
- **Orchestrator** — coordinates, aggregates, handles failures
- **Platform Provider** — adapter.fetch() returns list[Job], nothing else
- **Handler** — filters, deduplicates, classifies ATS type, resolves company, persists

### Scoring is hybrid (Phase 2.2b)
Deterministic formula for structured signals (Glassdoor rating, layoff flag,
salary vs floor, recency). LLM layer for unstructured signals (job description
text, implicit company stage hints). LLM adjustment is bounded (±0.1) so it
cannot override hard signals.

### Company is a first-class entity
Companies are enriched once and cached in SQLite with a TTL (default 7 days).
Multiple jobs from the same company share one Company record. Greenhouse/Lever
board slugs are discovered dynamically from apply URLs — no seed lists.

### No paid APIs
All enrichment providers use free access:
- Layoffs.fyi → Airtable backend (free, key extracted from devtools)
- Glassdoor → HTTP scraper (httpx + BeautifulSoup, Playwright fallback)
- Levels.fyi → internal API endpoint (discovered via devtools)

### Executive Placements discovery + ATS adapter (Phase 2.3e)

SA recruiter-listing board (executiveplacements.com) — South Africa's largest at ~7,880 active
listings and 2.5M monthly visitors.

**Discovery:** Bot level 1 — plain `httpx` POST works without browser or credentials.
- Feed: `POST /jobList.asp` with `kwds`, `city`, `start` (pagination by 10)
- Description: `POST /getJobDescription.php` with `jobID` + `kwds` → HTML fragment
- Apply URL format: `/cvs.asp?jobID={jobID}`
- `company_name` is the recruiting agency name (only visible on detail page) — hardcoded `"EP Recruiter"` until we scrape the detail page
- `currency` hardcoded `"ZAR"`
- BeautifulSoup gotcha: `html.parser` lowercases all attribute names — must use `data-jobid` (not `data-jobID`)

**ATS apply (Phase 2.3e extension):** EP and JobPlacements.com are the **same backend platform** —
login via EP sets a cookie on the `jobplacements.com` domain. The logged-in apply path is one-click
(XHR POST to `Apply_Job.asp`) — no form filling or CV upload, profile/CV already stored.
`get_form()` returns an empty `FormSpec` (zero questions); `ApplicationRunner` skips the resolver pass.

Apply flow:
1. Check `jobplacements.com/liHomeC.asp` for logout link — if present, session active
2. Otherwise POST to `executiveplacements.com/login2.asp` with credentials
3. Navigate to `jobplacements.com/Display_Job_Details_Full.asp?jobid={jobID}`
4. Click `.btn-orange` "Apply For This Job" → poll for `joblistI.asp?applied=` redirect

**Credentials:** `executive_placements_username`, `executive_placements_password` in `CredentialsStore`.

### Glassdoor SA enrichment scraper (Phase 2.2a.1)
The existing `GlassdoorProvider` targets `glassdoor.com` only and returns no data
for South African companies (Capitec, PBT Group, etc.). SA companies are listed on
`glassdoor.co.za` with the same Employer ID scheme (e.g. Capitec = EI_IE426668).

**What it does:** Adds a SA domain fallback to the existing scraper — if a
`glassdoor.com` search returns no match, retry against `glassdoor.co.za`.

**How it works:**
1. Existing search logic unchanged for `.com`
2. On empty result, reconstruct search URL with `glassdoor.co.za` base
3. Parse response using the same BeautifulSoup selectors (page structure is
   identical — same React app, same data attributes)
4. Playwright fallback path updated identically
5. Integration test: Capitec Bank (EI_IE426668) as canonical SA canary

**Key dependencies:** `envoy/enrichment/providers/glassdoor.py` only —
no schema or runner changes required.

**Caveat:** SA `.co.za` pages may have stricter bot detection than `.com`.
Test both httpx and Playwright paths before shipping.

### Web Search Enrichment — DDG + LLM signal extraction (Phase 2.2a.2)

All three legacy enrichment providers (Glassdoor, Layoffs.fyi, Levels.fyi) return no data
for South African companies — small recruiters, consultancies, and private firms have no US
presence and aren't listed on major review platforms. This caused `company_score` to always
collapse to 0.5 (no contributing signals). The fix replaces all three with a single
DuckDuckGo News + LLM provider that works for any company by name.

**What it does:** Fires one DDG News query per company (`"{company_name}" South Africa`,
`region="za-en"`, `timelimit="y"`), falls back to DDG Text if no news results, then runs
one LLM pass over the top 10 snippets to extract structured signals stored as `risk_signals`
on the Company record.

**Signal schema** (`company.risk_signals`):
```python
[
    {
        "label":      "Series B funding round closed",  # concise factual description
        "valence":    "positive",                       # positive | negative | neutral
        "severity":   "medium",                         # high | medium | low
        "date":       "2024-11",                        # YYYY-MM or YYYY-MM-DD
        "confidence": 0.85                              # 0.0–1.0
    }
]
```
`None` = provider never ran (don't penalise); `[]` = ran and found nothing (neutral).

**How it integrates into scoring:**
- `compute_llm_fit` (`envoy/scoring/llm_fit.py`) renders `risk_signals` first in the company
  context section (confidence ≥ 0.6, capped at 5). This is the primary integration point — the
  LLM reads news signals before evaluating the job description.
- `JobScorer._web_signals_signal()` aggregates deltas for the `score_breakdown` dashboard panel
  (diagnostic only — `run.py` overwrites the final score with the LLM score).

**Architecture decisions:**
- Web search is the **sole active enrichment provider**. Legacy providers (Glassdoor, Layoffs.fyi,
  Levels.fyi) disabled (`false`) in config. Code kept dormant for potential future global-board use.
- Single `DDGS()` instance per provider (not per call) — session reuse is the primary rate-limit mitigation.
- `_apply_signal_mappings()` maps high-confidence signals (≥0.8) to existing Company fields
  (`layoff_flag`, `layoff_date`, `headcount_trend`, `funding_stage`) — only sets fields currently
  unset to prevent noisy web data from overriding clean data.
- `config.enrichment.providers.web_search: true` is the only enrichment provider enabled.

**Key dependencies:** `duckduckgo-search>=8.0.0`, `envoy/llm/client.py`, `envoy/enrichment/base.py`.
**Provider:** `envoy/enrichment/providers/web_search.py`, `WebSearchEnrichmentProvider`.

### Hire Resolve SA discovery + ATS adapter (Phase 2.3e)

Hire Resolve (hireresolve.co.za) is a SA specialist tech recruitment firm. Job board: **WP Job Manager** (WordPress plugin). Apply flow: **Simplify HR** ATS at `hireresolve.simplify.hr`.

**Discovery — WP REST API (Level 1):**
- Endpoint: `GET /wp-json/wp/v2/job-listings?per_page=100&page=N&search={term}&status=publish` (note: hyphen, not underscore)
- 6,693 active listings. Pagination via `X-WP-TotalPages` response header.
- `_application` meta field = apply URL (`https://hireresolve.simplify.hr/vacancy/{code}`). Falls back to job detail page URL when empty.
- `_company_name` always "Hire Resolve" (recruiter — actual client hidden in description). `_job_location` consistently empty — location extracted by scanning description for SA city names. `_job_salary` format: "R300 000" or "R1 500 000" (single value, min == max).
- `external_id = f"hire_resolve_{wp_post_id}"`. `currency = "ZAR"`.

**ATS apply (Level 1 — pure httpx, no browser):**
- Apply URL: `https://hireresolve.simplify.hr/vacancy/{code}` → apply page at `/Vacancy/Apply/{code}`
- Three-step flow: (1) GET apply page → CSRF token (`__RequestVerificationToken`) + session cookie; (2) POST `/File/UploadCv` multipart → `{"fileId": <int>, "fileName": "<str>"}` JSON; (3) POST `/Vacancy/Apply/{code}` with all fields.
- **No login required** — public form, no account needed.
- Standard form fields: `ApplicationForm.FirstName`, `ApplicationForm.LastName`, `ApplicationForm.Email`, `ApplicationForm.Phone`, `ApplicationForm.GenderId` (1=Male, 2=Female), `ApplicationForm.NationalityId` (1=South Africa default), `ApplicationForm.WorkEligibilityId` (1=citizen/PR, 2=visa, 3=sponsorship), `ApplicationForm.UploadedCvFileId` (from upload), `ApplicationForm.AcceptTermsConditions` (always "true").
- Success detection: final URL contains "ApplicationSuccess" or response body contains "application has been submitted".
- **ATS classifier:** `"hireresolve.simplify.hr" in host` → `"hire_resolve"`. `board_token` = vacancy code (e.g. "ndvtnr").

**Confirmed via live audit (2026-04-07):** REST API accessible, upload endpoint `/File/UploadCv` returns `{"fileId": N, "fileName": "cv.pdf"}`, apply form public (no auth required).

### Career Junction (Phase 2.3e + ATS)
Career Junction (careerjunction.co.za) is a South African job board owned by the
**Stepstone Group** (same platform as irishjobs.ie). No public API or RSS feed.

**Discovery** — two-phase HTML scraping:
1. Search pages (`/jobs/results/?Keywords={term}&Page={n}`) — 25 results/page, `.module.job-result` cards
2. Detail pages (`/{slug}-job-{id}.aspx`) — JSON-LD `JobPosting` schema for description/dates; company name from `a[href*="/companies/"]`
- Apply URL always on CJ domain: `/application/apply-link/{id}`
- Job ID extracted from URL: `re.search(r'-job-(\d+)\.aspx', url).group(1)`
- Bot detection: PerimeterX passive mode — plain httpx loads pages cleanly
- Adapter: `envoy/discovery/adapters/careerjunction.py` (`name = "careerjunction"`)

**Apply flow (verified with real account, 2026-04-06):**
- `/application/apply-link/{id}` shows a two-step pre-filled form: email + CV on file
- **No screening questions** — purely CV-on-file, one-click apply
- `third_party` jobs (majority): `input[name="ApplyNow"]` has class `third-party-apply`; POST response opens external employer URL in new tab. External URL not in page HTML — captured from the popup tab after submit.
- `native` jobs (minority): POST stays within CJ, no external redirect
- Auth: persistent Chrome profile (CDP) — no credentials stored; one-time manual login required
- Adapter: `envoy/ats/careerjunction.py`

**ATS classifier:** `careerjunction.co.za` + `/application/apply-link/` in URL → `"careerjunction"`

### SmartRecruiters ATS adapter (Phase 3 + 2.3e)

SmartRecruiters is both a secondary discovery source and an ATS platform. Bot level: **Level 2** (DataDome on `jobs.smartrecruiters.com`; Seon session tokens generated at runtime).

**Discovery (secondary adapter):**
- `secondary = True` — accumulates company identifiers from apply URLs via `get_companies_with_board_token("smartrecruiters")`
- Per-company listing API: `GET https://api.smartrecruiters.com/v1/companies/{companyId}/postings` — accessible via plain httpx (no bot protection on `api.smartrecruiters.com`)
- Pagination: offset-based, `?limit=100&offset={n}`, stops when `len(content) < limit`
- Board token = company identifier only (e.g. `"Stripe"`) — not `companyId/postingId`
- `external_id = f"smartrecruiters_{postingId}"`
- `apply_url` from `raw["applyUrl"]`; falls back to `https://jobs.smartrecruiters.com/{companyId}/{id}`

**`get_form()` — `window.__OC_CONTEXT__` extraction:**
- Navigate to apply URL via Playwright (persistent Chrome profile, `BrowserManager`)
- Wait for `window.__OC_CONTEXT__.screeningConfiguration !== undefined` (injected server-side into the HTML)
- Extract `publicationUuid`, `companyIdentifier`, and `screeningConfiguration.questions`
- Falls back to standard questions only if `__OC_CONTEXT__` times out (board page load failure)
- Board token stored as `"{companyIdentifier}/{publicationUuid}"` on the `FormSpec`

**Screening question types (SR → field_type mapping):**
```
radio       → multi_value_single_select  (Yes/No synthesised if no answerOptions)
text        → input_text
textarea    → textarea
currency    → input_text
select      → multi_value_single_select
multiselect → multi_value_multi_select
```

**`submit()` — TODO (Phase 3-SR-submit):**
- Still a stub raising `NotImplementedError`
- Requires Playwright form-filling against Angular SPA with shadow DOM
- `spl-input` custom elements host `<input>` inside shadow roots — normal Playwright selectors don't reach them
- Seon session token generated at runtime by the Angular app — must execute in browser context
- Submission endpoint: `POST /oneclick-ui/api/company/{id}/publication/{uuid}/application` (DataDome protected, browser-only)
- Payload: `{ profile, metadata, answers, consent, consentDecision, creator, seonSession, serverTrackingParams, utmTracking }`

**URL formats handled by `_parse_sr_url()`:**
1. Standard: `https://jobs.smartrecruiters.com/{company}/{postingId}` → `(company, postingId)`
2. Title slug: `.../744000118333897-senior-engineer` → strips slug, returns numeric ID
3. Oneclick-ui: `.../oneclick-ui/company/{company}/publication/{uuid}` → `(company, uuid)`

**ATS classifier:** `jobs.smartrecruiters.com` or `careers.smartrecruiters.com` → `"smartrecruiters"`

### e-Merge IT Recruitment discovery + ATS adapter (Phase 2.3e)

e-Merge (e-merge.co.za) is a niche South African IT recruitment agency with an active job board (~60+ listings). WordPress site with category-paginated listings and Contact Form 7 (CF7) apply forms. Bot detection: none — plain httpx works cleanly (Level 1).

**Discovery:** Category-based (not keyword-driven) — site organises by tech domain: `/java-jobs/`, `/cloud-jobs/`, `/c-net-jobs/`, `/data-jobs/`, `/web-mobile-jobs/`, `/devops-jobs/`, `/security-jobs/`. Each page lists ~12 jobs; pagination at `/{category}/2/`, etc. `external_id = "emerge_{wp_post_id}"` using the CF7 `_wpcf7_container_post` hidden field. Company: actual client name if visible; `None` otherwise (e-Merge is the recruiter).

**ATS apply (Playwright, Level 2):** Apply URL is the job detail page itself (CF7 form lives there). `get_form()` returns an empty `FormSpec` — CV is the only submission artefact. Flow: (1) navigate to job page via Playwright; (2) extract CF7 hidden fields (`post_id`, `form_id`, `unit_tag`) stored as JSON in `board_token`; (3) upload CV via `input[type="file"]`; (4) handle reCAPTCHA (v3 invisible auto-passes via stealth; v2 checkbox via `CaptchaSolver`); (5) submit and wait for `.wpcf7-mail-sent-ok` or JSON `{"status":"mail_sent"}`. No credentials required.

**ATS classifier:** `"e-merge.co.za" in host` → `"emerge"`

### Email ATS adapter (mailto: apply paths)

When a job's `apply_url` is a `mailto:` link (or a plain email address), the standard ATS automation path doesn't apply. `EmailATSAdapter` handles these by composing and sending an application email via `GmailClient`.

**What it does:** Constructs an email with the candidate's cover letter as the body and CV as an attachment. The From address uses the `+app{id}` alias scheme so Phase 5b Gmail monitoring can link employer replies to the application automatically.

**`get_form():`** Returns a minimal `FormSpec` with a single `textarea` field for the email body — pre-filled with the cover letter generated by Phase 4c. `ApplicationRunner` runs the resolver pass as normal so the cover letter is included in `submitted_form_json`.

**`submit():`** Calls `GmailClient.send_message()`. If `gmail_client` was not injected (not configured), returns `ApplicationResult(success=False)` with a clear message — never raises.

**ATS classifier:** `apply_url.startswith("mailto:")` or regex match of plain email address → `"email"`

### LLM fit signal (Phase 2.2b scorer extension)

`envoy/scoring/llm_fit.py` adds an LLM-backed signal that evaluates job description + candidate profile and returns a bounded adjustment in `{-0.10, -0.05, 0.00, +0.05, +0.10}` applied to the deterministic `final_score`. The LLM reads what the deterministic scorer cannot: tech stack alignment, seniority match, role quality signals, and red flags in the description.

**How it works:**
- Categorical fit level → score delta: `excellent +0.10`, `good +0.05`, `neutral 0.00`, `poor -0.05`, `bad -0.10`
- Results cached in SQLite keyed on `(job_id, candidate_fit_hash)` — LLM called once per job per candidate profile state
- Skipped if description < 100 chars (nothing useful to read)
- Applied after deterministic scorer; final score clamped to [0, 1]

### Location compatibility resolution (scorer)

`envoy/scoring/location.py` provides LLM-backed location compatibility checking with SQLite caching. Used by `JobScorer` for jobs where the deterministic location signal (exact string match) is insufficient — e.g. "Cape Town" vs "CPT" or "Western Cape".

**How it works:**
- `resolve_location_compat(job_locations, candidate_locations, llm)` → `{job_location: compatible}` dict
- Non-geographic terms (`remote`, `anywhere`, etc.) bypassed before LLM call
- Cached by `(job_location_hash, candidate_locations_hash)` — avoids re-calling LLM for repeat combinations
- Integrated into the `remote/location` scoring signal in `JobScorer`

### OfferZen visibility monitor (Phase OZ)

OfferZen is a reverse-recruitment platform where candidates are visible to companies. The candidate's profile goes live for 28 days, then enters a 14-day cooldown before they can reapply. Missing the reapply window means losing weeks of visibility.

**What it does:** Polls the candidate's OfferZen dashboard, detects state transitions, and automatically clicks "Reapply to OfferZen" when the cooldown ends. After a successful reapply, sends a brief email to the Talent Advisor via `GmailClient`.

**State cycle:** `vacant → submitted_for_review → live (28 days) → post_live/cooldown_period (14 days) → vacant`

**How it works:**
- `GET /candidate/{slug}/initial_state` (authenticated via persistent Chrome profile) — JSON response with `state`, `days_remaining`, TA name
- If state not in `_NO_REAPPLY_STATES` (`live`, `submitted_for_review`, `unknown`), clicks the reapply button
- Sends TA email via `GmailClient.send_message()` on successful reapply
- Exposes `OfferZenStatus` dataclass: `state`, `days_remaining`, `reapplied`, `ta_name`
- Entry point: `python -m envoy.platforms.offerzen` or `OfferZenMonitor(config, db, notifier, gmail_client).run()`

**Key dependencies:** `BrowserManager` (authenticated Chrome profile), `GmailClient` (TA email).
**Credentials:** OfferZen login stored in persistent Chrome profile — no separate credential entry.

### Wellfound Discovery Adapter (Phase WF)

Wellfound (formerly AngelList Talent) is a startup-focused job board. All discovery uses Playwright
(persistent Chrome profile via BrowserManager) because the site is a React SPA — plain httpx returns
a 1.7 KB JavaScript shell.

**Bot detection:** None on listing/search pages. DataDome only on the native apply flow
(`?autoOpenApplication=true`) — which the adapter never touches. Sessions are stable across
Chrome restarts.

**Discovery flow:**
1. `CandidateProfile.roles` → search terms
2. Each term resolved to a Wellfound role slug via: DB cache → `_STATIC_SLUG_MAP` → normalised
   URL probe → Playwright autocomplete search
3. Paginate `/role/r/{slug}?page=N` (remote only, configurable) — Playwright + BeautifulSoup
4. Extract job title, company slug, salary, remote flag, date per listing
5. `ContactLookupProvider` run per unique company (5-step chain: hint → website → GitHub → DDG → pattern)
6. If confidence ≥ `min_contact_confidence` (0.70): `apply_url = "mailto:{email}"` → feeds `EmailATSAdapter`
7. If no confident email: `apply_url` = Wellfound job page — stored/enriched/scored but not auto-submitted

**Slug resolution:**
- `wellfound_role_slugs` DB table caches `search_term → slug` — Playwright search only runs once per unique term
- `_STATIC_SLUG_MAP` covers ~40 common SWE/BA/PM role titles statically
- Unknown slugs: normalised candidate (lowercase+hyphens) is URL-probed; falls back to autocomplete search

**URL patterns:**
- Remote listings: `https://wellfound.com/role/r/{slug}?page=N`
- All listings: `https://wellfound.com/role/{slug}?page=N`
- Job page: `https://wellfound.com/company/{slug}/jobs/{numeric-id}-{title-slug}`

**`external_id`:** `wellfound_{numeric-job-id}` — extracted from the numeric prefix of the job URL slug.

**Config (`discovery.wellfound`):**
- `remote_only: bool = True` — use `/role/r/` (remote jobs only)
- `max_pages: int = 3` — pages per slug (~25–30 jobs/page)
- `min_contact_confidence: float = 0.70` — minimum confidence for mailto: apply URL

**Key dependencies:** `BrowserManager` (Playwright CDP), `ContactLookupProvider` (5-step email chain),
`CandidateProfile.roles` (search terms), `wellfound_role_slugs` DB table.
**Credentials:** Wellfound login via persistent Chrome profile — no separate credential entry needed.
**Adapter:** `envoy/discovery/adapters/wellfound.py` (`name = "wellfound"`).

### PeoplePerHour Discovery + Proposals (Phase PPH)

PeoplePerHour (PPH) is a UK-based freelance marketplace. Adapter discovers open
projects via keyword search, filters vague briefs, and generates a proposal for
human review — no automated submission (PPH requires proposal credits).

**Bot level:** 1 — plain httpx, server-side rendered HTML, no bot detection.

**Discovery URL:** `https://www.peopleperhour.com/freelance-jobs?search={term}&sort=latest&location=remote&page={n}`

**Two-pass approach:**
1. Search results page → collect job URLs + basic info (~20 per page)
2. Per-job detail page → full description, GBP budget, experience level, tags
   (needed for LLM scoring and vague-brief detection)

**Vague requirement filter:** Applied after detail fetch, before DB write.
Hard-drops listings with < 150 chars description OR matching regex patterns for
briefs that defer all requirements ("I'll give you the material", "TBD", "details
to follow"). Heuristic-only — keeps discovery fast.

**Proposal flow:**
- `PeoplePerHourATSAdapter.get_form()` returns a two-field `FormSpec`:
  - `proposal_text` (textarea, "Proposal (cover letter)") — label triggers
    ApplicationRunner step 9's cover letter auto-inject
  - `bid_amount` (input_text, optional) — pre-filled from posted budget via
    resolver L1 `bid_amount` special case in `_level1_profile()`
- No `submit()` — all PPH applications land in `awaiting_approval`; candidate
  reviews, edits, then pastes into PPH manually (preserving proposal credits)

**Discord notification:** After scoring, `_notify_pph_matches()` in the orchestrator
queries for newly discovered PPH jobs scoring ≥ `min_match_score` (within 1 hour)
and fires a `💼 PPH Match` Discord ping with score + budget.

**Job ID:** numeric suffix from URL (`pph_{id}`). `currency = "GBP"` (from detail
page £ value). `remote = True` always (only remote search is used).

**Key dependencies:** `httpx`, `beautifulsoup4`, `envoy/ats/resolver.py` (bid_amount L1),
`envoy/email/notifier.py` (pph_match category).
**Files:** `envoy/discovery/adapters/peopleperhour.py`, `envoy/ats/peopleperhour.py`.

### Freelancer.com Discovery + ATS Adapter (Phase FL)

Freelancer.com is the world's largest freelance marketplace. Projects are discovered via
the unauthenticated public REST API — no browser, no credentials required (Level 1 httpx).

**Key constraint:** Bidding costs Connects (6/month on free tier, each bid uses credits).
**Never auto-bids.** All applications land in `awaiting_approval`. Candidate reviews the
LLM-drafted proposal and submits manually to preserve Connect budget.

**Discovery flow:**
1. `CandidateProfile.roles` keywords → skill tag IDs via static `_SKILL_KEYWORD_MAP`
   (e.g. "python" → [13, 113], "react" → [759])
2. `GET /api/projects/0.1/projects/active/?jobs[]={skill_id}&limit=100&offset={n}` per skill ID
3. Filter: `local=False`, not expired (`time_submitted + bidperiod*86400 < now`)
4. Dedup across skill IDs by `external_id = "freelancer_{project_id}"`
5. Competition signals extracted from project-level `bid_stats` — no extra API calls

**Competition signals (`job.raw`):**
- `bid_count` — total bids on the project (from `bid_stats.bid_count`)
- `project_age_hours` — hours since `time_submitted`
- `recommended_bid` — avg bid amount (from `bid_stats.bid_avg`)
- `budget_type` — `"fixed"` or `"hourly"`

Note: per-bidder experience/rating data (`pct_high_experience`, `avg_competitor_rating`)
requires authentication and is not available on the free unauthenticated API.

**LLM + Python scoring integration:**
- Competition block injected as `FREELANCER COMPETITION DATA:` section in `analyse_job_llm()` prompt (context only)
- `bid_count` labelled with saturation tier: `low competition` (<20), `competitive` (20–49), `saturated` (≥50)
- LLM scores technical fit; Python applies deterministic win-probability discounts in `_apply_hard_score_caps()`:
  - `bid_count ≥ 50` (saturated): −0.20 from LLM fit score
  - `bid_count ≥ 20` (competitive): −0.10 from LLM fit score
  - `bid_count ≥ 50 AND project_age_hours ≥ 168` (dead project): hard cap at 0.20

**`company_name`:** always `None` — Freelancer hides client identity by design.
`role_type` is always `"contract"` — all Freelancer projects are freelance engagements.

**ATS classifier:** `"freelancer.com/projects/"` in URL → `"freelancer"`.

**Config (`discovery.freelancer`):**
- `max_pages: int = 3` — pages per skill ID (~100 projects/page)
- `max_jobs: int = 60` — cap per skill ID

**Key dependencies:** `httpx`, `envoy/scoring/llm_fit.py` (competition injection),
`CandidateProfile.roles` (search terms → skill ID mapping).
**Files:** `envoy/discovery/adapters/freelancer.py`, `envoy/ats/freelancer.py`.

### Twine.net Discovery + ATS Adapter (Phase TW)

Twine (twine.net) is a UK-based freelance marketplace (~750K freelancers). Discovery uses the
fully public REST API — no authentication required (Level 1 httpx).

**Key constraint:** Twine free accounts cannot pitch on popular jobs (≥25 pitches). These are
filtered at discovery time via `num_of_pitches >= 25 AND NOT no_pitch_limits`.
**Never auto-submits.** All applications land in `awaiting_approval`. Candidate reviews and
submits manually from their Twine account.

**Discovery flow:**
1. `CandidateProfile.roles` keywords → Twine role slugs via static `_ROLE_SLUG_MAP`
   (e.g. "python" → ["developer", "back-end-developer"], "react" → ["front-end-developer", "web-developer"])
2. `GET /api/notices/collaboration?roles[]={slug}&state=active&limit=20&page={n}&include_state=1` per slug
3. Filter: `active != False`, not expired (`expires_at < now`), not pitch-gated (`num_of_pitches >= 25`)
4. Dedup across role slugs by `external_id = "twine_{collab_id}"`
5. Apply URL routing by job type:
   - `external=false` (native Easy Apply, ~20%): `apply_url = links.ats_main` → `twine.net/ats/{slug}`
   - `external=true` (scraped externals, ~80%): follow JWT redirect URL via httpx HEAD → real ATS URL

**Competition signals (`job.raw`):**
- `num_of_pitches` — pitches submitted so far
- `no_pitch_limits` — True = unlimited applicants (Pro client feature)
- `featured` — True = boosted/promoted listing

**LLM scoring integration:**
- Competition block injected as `TWINE COMPETITION DATA:` section in `analyse_job_llm()` prompt
- `num_of_pitches` labelled: `low competition` (<10), `competitive` (10–24), `saturated` (≥25)
- Hard cap: `num_of_pitches >= 25` → `interview_score = 0.10` (hard floor — job is unbiddable for free accounts; `no_pitch_limits=True` bypasses this)
- Hard cap: `num_of_pitches >= 20` → `interview_score − 0.20` (floor 0.10) — approaching limit, likely to gate before proposal is ready
- Hard cap: `num_of_pitches >= 10` → `interview_score − 0.10` (floor 0.10)

**Session cookies:** `auth` + `twine_sid` stored in CredentialsStore as `twine_auth_cookie` and
`twine_sid_cookie`. Used only for JWT redirect resolution on external jobs — discovery itself
is fully unauthenticated and works without cookies.

**`company_name`:** Twine client username (only non-private field available).
`role_type` is always `"contract"` — all Twine projects are freelance engagements.

**ATS classifier:** `"twine.net/ats/"` in URL → `"twine"`. External jobs resolved to their
real ATS domain are classified by existing rules (Greenhouse/Lever/etc. as normal).

**Config (`discovery.twine`):**
- `max_pages: int = 3` — pages per role slug (~20 listings/page)
- `max_jobs: int = 60` — cap per role slug

**Key dependencies:** `httpx`, `envoy/scoring/llm_fit.py` (competition injection),
`CandidateProfile.roles` (search terms → slug mapping).
**Files:** `envoy/discovery/adapters/twine.py`, `envoy/ats/twine.py`.

### Truelancer Discovery + ATS Adapter (Phase TL)

Truelancer (truelancer.com) is a global freelance marketplace with a fully public REST API — no authentication, no browser required (Level 1 httpx). Smaller market than Freelancer.com; competition thresholds calibrated accordingly.

**Discovery flow:**
1. `CandidateProfile.roles` keywords → Truelancer skill slugs via static `_SKILL_SLUG_MAP` (text slugs, not numeric IDs)
2. `GET https://api.truelancer.com/api/v1/projects?skillName={slug}&listType=skill&page=N` — ~15 results/page, paginated via `next_page_url`
3. Filter: `addon_private == 1` (skip), `status != 2` (skip inactive)
4. Dedup across skill slugs by `external_id = "truelancer_{id}"`
5. Detail pass: `GET /api/v1/projects/{id}` → `job["description"]` (full text vs ~163-char truncated listing)

**Competition signals (`job.raw`):** `bid_count` (total_proposals), `project_age_hours`, `budget_type` ("fixed"/"hourly").

**Hard score caps (`_apply_hard_score_caps`):**
- `bid_count >= 20 AND age >= 168h` → cap at 0.20 (dead project)
- `bid_count >= 20` → deduct 0.15 (saturated)
- `bid_count >= 10` → deduct 0.10 (competitive)

**Key constraint:** Never auto-submits — bids cost Truelancer credits. All applications land in `awaiting_approval`. `TruelancerATSAdapter.submit()` raises `NotImplementedError`.

**Job fields:** `company_name=None` (client identity hidden), `remote=True`, `role_type="contract"`, `currency` from API (usually USD).

**Config (`discovery.truelancer`):** `max_pages: 3`, `max_jobs: 60`.
**Files:** `envoy/discovery/adapters/truelancer.py`, `envoy/ats/truelancer.py`.

### Upwork Discovery + ATS Adapter (Phase UP)

Upwork is the world's largest freelance marketplace. No API exists for job search — the REST API was deprecated December 2024, the new GraphQL API has no job search query, and RSS feeds were deprecated August 2024. Discovery must scrape the React SPA via Playwright.

**Bot level:** 2 — Cloudflare JS challenge auto-resolves within ~5s with a real Chrome persistent session. Plain httpx hits the challenge immediately.

**Discovery:** Playwright (BrowserManager). Search URL: `https://www.upwork.com/nx/jobs/search/?q={term}&sort=recency&page={n}`. Two-pass: parse job card stubs from search results (BeautifulSoup), then navigate to each job detail page for full description. `external_id = "upwork_{hex_job_id}"` (alphanumeric UID after `~` in job URL).

**Connects constraint:** Each proposal costs 6 Connects (~$0.90 at $0.15/Connect). Never auto-submits. All applications land in `awaiting_approval`. `UpworkATSAdapter.submit()` raises `NotImplementedError`.

**Proposal form:** `cover_letter` (textarea, required) + `bid_amount` (input_text, optional). `content_type="proposal"` triggers the freelance pitch generator in ApplicationRunner.

**Competition signals (`job.raw`):** `num_proposals`, `project_age_hours`, `rate_type`, `experience_level`.

**Hard score caps (interview_score, calibrated to Freelancer thresholds):**
- ≥50 proposals AND ≥168h old → cap at 0.10 (dead project)
- ≥50 proposals → interview_score − 0.20 (floor 0.10)
- ≥20 proposals → interview_score − 0.10 (floor 0.10)

LLM prompt labels: < 20 = "low competition", 20–49 = "competitive", ≥ 50 = "saturated".

**`get_form()` pitch-limit check:** Before generating a proposal, `TwineATSAdapter.get_form()` fetches the current `num_of_pitches` via the single-item API (`/api/notices/collaboration/{id}`). If the count has grown to ≥25 since discovery, it raises `ATSBlockedError` immediately rather than wasting LLM work on an unbiddable listing.

**`role_type`:** always `"contract"` — forced in `llm_fit.py` source tuple; set on Job at discovery time.
**`currency`:** `"USD"` (Upwork default). **`company_name`:** `"Upwork Client"` (identity hidden until hired).

**Files:** `envoy/discovery/adapters/upwork.py`, `envoy/ats/upwork.py`.

### Hitmarker Discovery Adapter (Phase HM)

Hitmarker (hitmarker.net) is one of the largest dedicated game dev and esports job boards (~5,900 active listings). Discovered during market research (2026-04-10) to use a Typesense search backend whose API key is injected server-side into every public page — no login, no browser, no scraping required.

**What it does:** Fetches all active game dev listings from Hitmarker's Typesense search API and maps them to `Job` objects. `apply_url` is the direct employer ATS URL — existing classifiers (Greenhouse, Lever, Workday, SmartRecruiters) handle it automatically. No new ATS adapter required.

**How it works:**
1. `GET https://hitmarker.net/jobs` → extract `TSSK` (Typesense scoped API key) from inline `<script>TSSK = "..."</script>` tag using regex
2. `POST https://search.hitmarker.com/multi_search?x-typesense-api-key={TSSK}` with `collection=hitmarker_jobs_open`, `q=*`, `sort_by=postDate:desc`, `per_page=250`, paginated
3. `results[0]["found"]` gives total; paginate until exhausted or `_MAX_PAGES` (40) reached
4. Each hit's `document` maps directly: `jobApplicationUrl` → `apply_url`, `jobDescriptionHtml` → description (HTML-stripped), `postDate` (unix timestamp) → `posted_at`, `jobLocation[].type=="remote"` → `remote=True`, `jobSalary` string → salary_min/max/currency/period via regex

**Key dependencies:** `httpx` (Level 1, no browser). `_TSSK_RE = re.compile(r'TSSK\s*=\s*"([^"]+)"')`.

**Caveats:**
- TSSK is a read-only search key injected publicly — it may rotate between runs. Re-fetched fresh on every discovery cycle.
- 401 from Typesense = key rotated; adapter logs a warning and returns `[]` (non-fatal).
- ATS distribution in top 250 listings: Workday 30%, Greenhouse 13%, SmartRecruiters 4%, Workable 4% — all handled by existing classifiers.
- `external_id = f"hitmarker_{doc['id']}"` — Typesense IDs are numeric strings in the 1.6M+ range.

**Files:** `envoy/discovery/adapters/hitmarker.py`.

### Review Queue — Human-in-the-loop UI (Phase RQ)

General-purpose review queue for any item that requires candidate approval before
an action is taken. Currently used for HN outreach drafts; designed to also handle
inbound reply drafts (Phase 11b) and any future draft-then-approve flows.

**What it does:** Items land in `review_queue` with a `type`, a `payload_original`
(the LLM-generated content), and an optional `payload_edited` (candidate edits).
The candidate reviews, optionally edits, then approves or rejects. Approval triggers
a type-specific action (e.g. send email via GmailClient for `outreach_draft`).

**How it works:**
- `review_queue` + `outreach_log` tables (added in `apply_review_queue_migration()`)
- `GET/PUT/POST /api/review` routes in `dashboard/api/routes/review.py`
- `ReviewView.vue` — dashboard view at `/review`, linked in navbar with badge count
- Badge = `blocked_count + needs_attention + reviewCount` (overview store)
- HN outreach drafter (`envoy/discovery/adapters/hn_drafter.py`) populates the queue
  during the orchestrator's `hn_outreach_drafts` stage

**Key dependencies:** `DatabaseTracker.create_review_item()`, `GmailClient` (for send on approve).
**Files:** `dashboard/api/routes/review.py`, `dashboard/frontend/src/views/ReviewView.vue`,
`envoy/discovery/adapters/hn_drafter.py`.

### GitHub Org Monitor (Phase GH)

Polls the GitHub Events API for companies mapped in the DB and writes pre-hiring
signals into `company.risk_signals` (alongside web_search signals). The LLM scorer
reads `risk_signals` without changes — GitHub signals flow into scoring automatically.

**What it does:** Watches GitHub org activity (new repos, new members, public repo
events, releases) for companies already in the `companies` table. Signals fire 2–8
weeks before a formal job posting, giving the candidate a head start.

**How it works:**
- `github_org` and `github_org_checked_at` columns added to `companies` table
- `github_events_cursor` table stores ETag + last event ID per org (incremental polling)
- Org discovery: slug probe (`GET /users/{slug}`) + GitHub Search API fallback; result
  cached as org slug or `""` sentinel (retried after `org_retry_days = 30` days)
- Event polling: `GET /orgs/{org}/events?per_page=100` with `If-None-Match` ETag header;
  HTTP 304 = no new events, zero parsing cost; page 1 only (sufficient for 24h cadence)
- Signal classification: rule-based, no LLM call. Events → signal dicts with
  `source: "github"` field so they coexist with web_search signals in the same JSON list
- `_merge_signals()` helper in `web_search.py` preserves non-web_search signals on each
  enrichment run; GitHub signals use the same merge approach in the opposite direction
- Runs as a separate orchestrator stage `github_monitor` (not inside EnrichmentRunner)
  to avoid blocking the discovery pipeline

**Signal types classified:**
- `MemberEvent` added → "Engineering team member added" (positive, conf 0.75)
- `MemberEvent` removed → "Engineering team member removed" (negative, conf 0.70)
- `CreateEvent` (repo) matching candidate skills → "New {tech} repo: {name}" (positive medium, conf 0.85)
- `CreateEvent` (repo) matching `_TECH_KEYWORDS` → "New tech repo: {name}" (positive low, conf 0.72)
- `PublicEvent` → "Repository made public: {name}" (positive low, conf 0.70)
- `ReleaseEvent` → "Release published: {tag}" (positive low, conf 0.65)

**Key dependencies:** `httpx`, `CredentialsStore` key `github_token`, `company_enrichment_history`
(already exists), `CandidateProfile.skills` (for relevance cross-reference).
**Files:** `envoy/github/monitor.py`, `envoy/github/__init__.py`.
**Credential:** `github_token` in CredentialsStore — personal access token, 5,000 req/hr free.
**Config:** `github_monitor.enabled: false` default (enabled via dashboard toggle once token is set).

### GitLab Org Monitor (Phase GL)

Polls the GitLab Groups API for companies mapped in the DB and writes pre-hiring signals
into `company.risk_signals` tagged `"source": "gitlab"`. Signals coexist with GitHub and
web_search signals in the same JSON list — the LLM scorer reads them without changes.
SA companies (PBT Group, iOCO, etc.) often use GitLab over GitHub, making this the natural
complement to the GitHub monitor.

**What it does:** Watches GitLab group activity (new projects, member join/leave) for
companies already in the `companies` table. Runs as a separate `gitlab_monitor` orchestrator
stage on the same 24h cadence as the GitHub monitor.

**How it works:**
- `gitlab_org` and `gitlab_org_checked_at` columns added to `companies` table
- `gitlab_events_cursor` table stores ETag + last event ID + last project ID per org
- Org discovery: slug probe (`GET /api/v4/groups/{slug}`) + search API fallback
  (`GET /api/v4/groups?search={name}&top_level_only=true`); cached as slug or `""` sentinel
- Event polling: two endpoints per cycle:
  1. `GET /api/v4/groups/{org}/events?per_page=100` with `If-None-Match` ETag (member events)
  2. `GET /api/v4/groups/{org}/projects?order_by=id&sort=desc&per_page=20` (new repos)
- Signal classification: rule-based, no LLM call
- `GitLabMonitor` extends `BaseVCSMonitor` ABC in `envoy/vcs/base.py` (shared orchestration
  loop, org resolution, cursor management, signal merge, candidate skill loading)
- `GitLabMonitor._upsert_cursor()` overrides the base to handle `last_project_id` extra column

**Signal types classified:**
- Member `joined` → "Engineering team member added" (positive, conf 0.75)
- Member `left`/`expired` → "Engineering team member removed" (negative, conf 0.70)
- New project matching candidate skills → "New {skill} project created: {name}" (positive medium, conf 0.85)
- New project matching `_TECH_KEYWORDS` → "New tech project created: {name}" (positive low, conf 0.72)

**OutreachEngine generalisation:** `envoy/outreach/engine.py` was updated to use
`_VCS_SOURCES = {"github", "gitlab"}` so GitLab signals also trigger outreach drafts.
The SQL query, signal parser, email prompt, and `source` field on `outreach_log` all
derive their VCS label dynamically from the signals rather than hardcoding "github".

**Key dependencies:** `httpx`, `CredentialsStore` key `gitlab_token`, `BaseVCSMonitor` ABC,
`CandidateProfile.skills` (for relevance cross-reference).
**Files:** `envoy/gitlab/monitor.py`, `envoy/gitlab/__init__.py`, `envoy/vcs/base.py`, `envoy/vcs/__init__.py`.
**Credential:** `gitlab_token` in CredentialsStore — PAT with `read_api` scope, 300 req/min.
**Config:** `gitlab_monitor.enabled: false` default (enabled via dashboard Settings → GitLab toggle).

### Proactive Outreach Engine (Phase 8)

VCS monitors (GitHub and GitLab) fire pre-hiring signals (member additions, skill-matched new
repos/projects) for companies already in the DB. When a company shows high-confidence signals
but has no active job posting, there is a narrow window to reach out before the JD exists —
before the candidate pool forms. This feature closes that loop.

**What it does:** Evaluates companies with GitHub signals against three eligibility gates, looks
up a contact email via `ContactLookupProvider`, drafts a signal-anchored cold email via LLM, and
routes the draft into the existing review queue for candidate approval. On approval, the email is
sent via `GmailClient` and a synthetic job + application record is created so the full reply
pipeline (email monitor, classification, state transitions) works without any new infrastructure.

**Three eligibility gates (`_is_eligible`):**
1. **Signal confidence** — at least one GitHub signal must have `confidence >= min_signal_confidence` (default 0.75). Low-confidence signals (ReleaseEvent 0.65, PublicEvent 0.70) are skipped.
2. **No qualifying job** — no existing job in DB for this company with `score >= min_match_score` and `source != 'outreach'`. If a real JD exists, outreach is unnecessary.
3. **No recent outreach** — no `source='outreach'` job for this company within `outreach_cooldown_days` (default 90). Prevents re-contacting the same company repeatedly.

**How it works:**
- `OutreachEngine(config, db, credentials, profile, llm).run()` — invoked as `outreach` stage in the orchestrator after `github_monitor`
- Contact lookup reuses `ContactLookupProvider` from `envoy/enrichment/providers/contact_lookup.py`; minimum contact confidence 0.70
- LLM email draft references at least one specific signal by label (e.g. "I saw you made take-home-backend public"). Same `SUBJECT:` parsing pattern as `hn_drafter`
- Synthetic job: `source="outreach"`, `external_id="outreach_{company_id}"` — `UNIQUE(source, external_id)` deduplicates across runs
- Application `adapter='outreach'`; `from_address = user+app{id}@domain` — `+app{id}` alias links employer replies via email monitor
- Review queue item type `outreach_draft` — existing `_send_email()` in `review.py` handles send + application state advance on approval

**Deduplication scenarios:**
- Same company signals again within cooldown → gate 3 blocks
- Company later posts a real job → gate 2 blocks future outreach; `previously_applied=true` surfaces context on the real job
- Two orchestrator runs, same company → `upsert_job` on `UNIQUE(source, external_id)` — no duplicate

**Application lifecycle after send:**
```
outreach approved → sent (from_address = +app{id})
    ↓
email monitor receives reply → +app{id} alias links to application → classifier runs
    ↓
interview_invite → interview_scheduled | rejection → rejected
```

**Key dependencies:** `ContactLookupProvider`, `GmailClient`, `review_queue` + `outreach_log` tables (already exist), `DatabaseTracker.upsert_job()`.
**Files:** `envoy/outreach/__init__.py`, `envoy/outreach/engine.py`.
**Config:** `outreach.enabled: false` default (enable via dashboard Settings toggle).
**Credentials:** none required beyond existing `gmail_*` credentials.

### Freelance Platform Bid Budget Tracking

Tracks the number of proposals remaining in the current billing period for each bid-limited freelance platform (Upwork, Freelancer.com, Truelancer, PeoplePerHour). The orchestrator checks the budget before prepping an application and decrements it when the application reaches `awaiting_approval`. If a platform's budget is 0, all jobs from that platform are skipped for the rest of the run.

**Why `awaiting_approval`?** Decrement fires when the proposal is ready for the candidate to review and submit — not when it is submitted — because on these platforms the LLM work (proposal text generation) is the expensive step and the candidate is going to use the result to bid.

**How it works:**
- `platform_bid_budgets` table: `platform (PK), proposals_remaining, proposals_per_period, period_days, period_start, updated_at`
- Seeded with free-tier defaults on first migration: Upwork 3/month, Freelancer 8/month, Truelancer 10/month, PPH 5/month
- Period auto-resets: `get_bid_budget()` checks if `period_start + period_days ≤ today`; if so, refills `proposals_remaining = proposals_per_period` and resets `period_start = today` before returning
- In-memory cache per cycle: `bid_budgets: dict[str, int]` is built once at the start of `_apply_to_candidates()` so multiple jobs from the same platform in one run each draw down the counter correctly
- Dashboard: Settings → Platforms tab shows remaining/total, days left, progress bar, and inline edit fields for remaining and per-period values. "Reset period" button restarts the period from today

**Key files:** `envoy/database/migration.py` (`apply_bid_budget_migration`, `_PLATFORM_BID_DEFAULTS`), `envoy/database/tracker.py` (`get_bid_budget`, `decrement_bid`, `set_bid_budget`, `get_all_bid_budgets`), `envoy/orchestrator.py` (`_apply_to_candidates`), `dashboard/api/routes/settings.py` (`/api/settings/bid-budgets`), `SettingsView.vue`.

**Caveats:**
- Budget is tracked per proposal (not per raw connect/credit) — the conversion from connects to proposals is the user's responsibility to configure
- Decrement is best-effort: if the DB write fails after a successful prep, the budget may undercount. This is intentional — undercounting is safe; overcounting wastes bids
- Twine is excluded — its restriction is per-job (≥25 pitches filter), not a global credit pool

### Data Controls — Backup + Delete (Phase DC)

Dashboard Settings Danger Zone providing scoped delete operations and a full DB backup.
No new DB tables — operates on existing schema.

**What it does:** Four delete categories (`candidate`, `jobs`, `system`, `all`) plus a hot
SQLite backup download. Each deletes a well-defined slice of the DB with proper FK ordering.
Nuclear reset (`all`) requires `{"confirm": "RESET"}` in the request body.

**How it works:**
- `DELETE /api/settings/data/{category}` in `dashboard/api/routes/settings.py`
- `GET /api/settings/backup` — uses sqlite3 backup API to stream a hot snapshot (safe under WAL mode)
- Frontend: Danger Zone section at the bottom of SettingsView.vue — magenta bordered, inline confirms,
  nuke requires typing "RESET" into an input before the button enables
- Delete order within each category respects FK constraints; cascades handle `status_history`
  (from `applications`) and `llm_score_cache` (from `jobs`) automatically
- System reset reseeds settings from `config.yaml` after deleting the `settings` table

**Key dependency:** Data Controls Registry in this file — every new table must be registered there.
**Files:** `dashboard/api/routes/settings.py`, `dashboard/frontend/src/views/SettingsView.vue`.

### Workday ATS Adapter (Phase 3e)
Workday is the dominant ATS at enterprise companies — banks, telecoms, large
corps. Bot difficulty: **Level 2–3** (Cloudflare + React SPA; `data-automation-id`
attributes are stable selectors across tenants and pierce shadow DOM cleanly).

**What it does:** `get_form()` discovers form questions for Workday career pages.
`submit()` is TODO — all applications are manual under the awaiting_approval model.

**Apply flow (confirmed via live audit on workday.wd5.myworkdayjobs.com, 2026-04-09):**
1. Apply URL: `https://{tenant}.wd3.myworkdayjobs.com/en-US/{board}/job/{slug}/{id}/apply/applyManually`
2. Step 1 — My Information: name, address, phone, source, prior worker flag
3. Step 2 — My Experience: resume upload, work history (often pre-filled from resume OCR)
4. Step 3 — Application Questions: custom per-company screening questions
5. Step 4 — Self Identify: optional EEO/diversity fields
6. Step 5 — Review + Submit

**Session and auth:**
- **Google SSO via persistent Chrome profile** — no credentials in `CredentialsStore`
- Log into Workday once in Chrome via Google; session cookies persist in `~/.envoy/chrome-profile`
- Sessions are tenant-specific — Google login on `cenovus.wd3` does NOT carry to `workday.wd5`
- If session expires, `_assert_not_blocked` raises `ATSSessionExpiredError` → ApplicationRunner shows "re-authenticate in Chrome" in the dashboard
- API endpoint for future session check (requires browser cookies, not httpx): `GET /wday/calypso/cxs/candidatehome/{tenant}/careers/userprofile`

**Key technical facts (confirmed from live research):**
- **React SPA, no `name` attributes** — all selectors use `data-automation-id`
- **`page.fill()` is mandatory** — `nativeInputValueSetter` sets DOM value but does NOT update React internal state, causing validation to block step advancement
- **Dropdown pattern:** click `input[type="text"]` inside `[data-automation-id="formField-{field}"]` → wait for `[data-automation-id="promptOption"]` → click target option
- **Each field auto-saves** via individual POST to `/wday/calypso/cxs/jobapplication/{tenant}/jobapplication/{appId}/{fieldName}` — no single form submit for Step 1
- **Application Questions gated** — direct API access returns 404 until Steps 1+2 are completed via the UI

**`get_form()` implementation:**
1. Parse tenant from URL hostname (`cenovus.wd3.myworkdayjobs.com` → `"cenovus"`)
2. Append `/apply/applyManually` if URL doesn't already point to the apply flow
3. Check auth via userprofile API; login via Playwright if session expired
4. Navigate; wait out Cloudflare (auto-resolves within ~5s for real Chrome sessions)
5. Return static Step 1 fields + any additional screening questions scraped from the DOM
6. Fallback: if navigation fails, return the static Step 1 list so `ApplicationRunner` always gets a usable `FormSpec`

**Step 1 standard fields** (static, consistent across all tenants):
`step1.source`, `step1.previousWorker`, `step1.country`, `step1.legalName--firstName`,
`step1.legalName--middleName`, `step1.legalName--lastName`, `step1.addressLine1`,
`step1.citySubdivision1`, `step1.postalCode`, `step1.phoneType`, `step1.countryPhoneCode`,
`step1.phoneNumber`. Dynamically scraped extras are prefixed `screening.*`.

**`board_token`:** set to the tenant string (e.g. `"cenovus"`).

**L1 resolver mappings added:**
- `"previously worked"` / `"previous worker"` / `"worked here before"` → `"No"` (hardcoded default)
- `"race"` / `"ethnicity"` / `"self identify"` → `"Prefer not to say"`
- `"how did you hear"` / `"referral"` → handled by existing resolver special case

**`submit()` strategy (TODO Phase 3e-submit):**
Fill each step via Playwright `page.fill()`. Use dropdown pattern. Advance via
"Save and Continue" button in `[data-automation-id="pageFooter"]`. Steps 1+2 must
be re-played to reach Application Questions even if filled in a prior `get_form()` call.

**Key dependencies:** `BrowserManager` (persistent Chrome profile), `httpx` (auth check),
`envoy/ats/resolver.py` (EEO + prior worker L1 mappings).
**File:** `envoy/ats/workday.py`.

### ATS two-phase apply (Phase 3)
Every ATS adapter exposes two methods, not one:
- `get_form(job) -> FormSpec` — fetches the job's custom questions before any answer generation
- `submit(job, filled_form: FilledForm) -> ApplicationResult` — posts the completed form

This separation is required so Phase 4c (LLM) can see the questions before generating answers.
`apply()` on the base class is removed in Phase 3 and replaced by this pair.

### Answer resolution pipeline (Phase 4)
When filling a FormSpec, each question is resolved through a priority chain:
1. **Candidate profile** — structured fields (name, email, work auth, salary). Confidence 1.0.
2. **Answer bank** — previously learned answers, matched by exact hash then LLM semantic check. Confidence 0.9.
3. **LLM generation** — only for `textarea` / open-ended fields. Confidence 0.7.
4. **Blocked** — required fields with no resolvable answer. Application moves to `needs_input` state.

### Semantic question matching (Phase 4)
The answer bank matches questions by asking the LLM:
> "Given this candidate, would these two questions have the same answer? Consider jurisdiction,
> company name, technology, and any other context that would change the response."

This is stricter than topic similarity — "Authorized to work in the US?" and "Authorized to work
in the UK?" do NOT match because the answer differs by jurisdiction.
Exact hash (normalized label) is checked first; LLM check is the fallback for misses.

### Answer bank normalization (Phase 4)
User-typed answers are never stored raw. Before persisting to `learned_answers`:
1. LLM reformats the answer into professional, well-structured English.
2. Dashboard shows the normalized version for user confirmation.
3. Both raw and normalized are stored (raw for audit, normalized for use).

### Application states

All applications are manual-submit only. The runner prepares everything and
holds at `awaiting_approval` — the candidate reviews and submits externally.

```
pending → form_fetched → ready_to_submit → awaiting_approval ── user submits externally ──► submitted
                │                                          │
                │                                          └─── user rejects ──► rejected
                │
                └─► needs_input  ←── user resolves ──► ready_to_submit

pending ──────────────────────────────────────────────► ats_blocked
form_fetched ─────────────────────────────────────────► ats_blocked
ready_to_submit ──────────────────────────────────────► ats_blocked
awaiting_approval ────────────────────────────────────► ats_blocked
                                                              │
                                              user unblocks ──► [resumes from prior state]
```
Applications in `needs_input` are held until all required questions are resolved.
Applications in `awaiting_approval` are held until the candidate submits manually.

**ATS blocking** (`ats_blocked` state): any ATS adapter method (`get_form` or
`submit`) may raise `ATSBlockedError` when it detects a bot-protection wall
(Cloudflare challenge, reCAPTCHA that can't be auto-solved, IP ban page, etc.).
`ApplicationRunner` catches this and transitions the application to `ats_blocked`,
preserving the pre-block state in a `blocked_from_state` column so the runner
knows where to resume.

**What triggers `ATSBlockedError`:**
- Cloudflare JS challenge / interstitial page detected in Playwright
- HTTP 403 / 429 with a bot-detection body (CF-Ray header present, etc.)
- CAPTCHA solver exhausted retries without success
- Any page load that lands on a non-form URL mid-apply

**Dashboard behaviour:**
- `ats_blocked` applications surface in the blocked queue (same panel as
  `needs_input`) with a distinct badge — "ATS Blocked" vs. "Missing Answers"
- User can open the apply URL in a real browser, complete the challenge, then
  click **Retry** in the dashboard — `POST /api/applications/{id}/retry` resets
  state to `blocked_from_state` and re-queues the application
- Discord notification fires immediately when an application hits `ats_blocked`
  (category: `ats_blocked`, emoji: 🚫)

**Schema additions (future — implement when ATS adapters need it):**
```sql
ALTER TABLE applications ADD COLUMN blocked_from_state TEXT;
ALTER TABLE applications ADD COLUMN blocked_at TIMESTAMP;
ALTER TABLE applications ADD COLUMN block_reason TEXT;   -- short human-readable reason
```

### ATS Dashboard (Phase 3a)
Vue 3 + Vite SPA, FastAPI backend, SQLite as source of truth. Four views:
- **Overview** — KPI counts (discovered, applied, response rate, interviews), sparklines, blocked alert
- **Jobs** — paginated/filterable job table, click-through to ATS apply URL, side panel with full enrichment
- **Companies** — enriched company profiles (Glassdoor rating, layoff risk, Levels salary, job count)
- **Applications** — submission history with status; blocked queue with LLM suggestions inline

Phase 3a delivers the blocked queue view and resolve endpoint.
Phase 3b adds a Settings view: score weight sliders, candidate prefs, application limits.
Phase 7 expands with full metrics, sparklines, and advanced monitoring.

Dashboard lives at `dashboard/` in the project root:
```
dashboard/
  frontend/     ← Vue 3 + Vite SPA
  api/
    main.py     ← FastAPI app
    routes/     ← one file per view domain
```

### Application submission audit log (Phase 4e)
At submit time, `ApplicationRunner` stores the full `FilledForm` as JSON in a new
`submitted_form_json` column on the `applications` table. Each answer includes the
resolution source (`profile` | `learned_exact` | `learned_semantic` | `llm`) and
confidence so the dashboard can render a per-question audit trail. The tailored CV
dict is also stored in `tailored_cv_json`.

Schema additions:
```sql
ALTER TABLE applications ADD COLUMN submitted_form_json TEXT;
ALTER TABLE applications ADD COLUMN tailored_cv_json TEXT;
```

Dashboard Applications view — clicking a row opens a side panel showing:
- Answer audit table: Field | Value | Source (colour-coded) | Confidence
- Cover letter text
- "View Tailored CV PDF ↗" link — `GET /api/applications/{id}/cv.pdf` regenerates
  the PDF on demand from `tailored_cv_json` + candidate `photo_path` via `render_pdf()`

This feeds into Phase 7 advanced monitoring (answer quality trends, LLM usage rate).

### currently_employed profile signal
`CandidateProfile` carries a `currently_employed: bool = True` field. When `False`,
`AnswerResolver` intercepts "current company" / "current employer" questions before
the general L1 mapping loop and returns `"N/A"` (required) or skips (optional).
This prevents stale `learned_answers` entries from overriding the unemployed state.
The Profile view "Currently unemployed" checkbox toggles this field; it defaults to
`True` so existing profiles without the key behave as before.

### Resume extractor date fields
`extract_structure()` in `envoy/resume/extractor.py` prompts the LLM to split
experience dates: `start` = start month/year only, `end` = end month/year only (or
`null` for explicitly ongoing roles). The Jinja2 template renders
`start – end` when `end` is present, or `start – Present` when `end` is `null`.
If re-extraction is needed (e.g. after changing the model), trigger it via
`PUT /api/profile` with `extract_resume: true`.

### LLM-generated search terms

`CandidateProfile.roles` is the sole source of search terms for all keyword-search discovery
adapters (hire_resolve, careerjunction, executive_placements, pnet). It is populated by
`generate_search_terms()` in `envoy/candidate/search_terms.py`, which takes the candidate's
`role_description`, resume structure, portfolio, and profile and asks the LLM to produce
10–25 realistic job-board search titles across six layers: explicit roles, resume titles,
synonyms, specialist titles, cross-domain roles, and seniority variants.

**Auto-generation on first run:** `run_discovery()` calls `_ensure_search_terms()` as a
pre-flight before adapters are instantiated. If `profile.roles` is empty and either
`role_description` or resume structured data is present, the LLM generates terms and saves
them back to the profile. Subsequent runs are no-ops (terms already exist). If neither source
is available, a warning is logged and adapters skip gracefully.

**Re-generation:** via the dashboard Profile view — the frontend calls the profile API which
invokes `generate_search_terms()` and saves the result. Any profile save that includes an
updated `role_description` or refreshed resume data will trigger fresh term generation.

**`config.candidate.roles` has been removed** — the static config list no longer exists.
All search term management goes through the profile.

**Key files:** `envoy/candidate/search_terms.py`, `envoy/discovery/run.py` (`_ensure_search_terms`),
`envoy/candidate/profile.py` (`CandidateProfile.roles`).

### Settings persistence (Phase 3b)
On first run, the dashboard-tunable settings are seeded to a `settings` table in
SQLite from `config.yaml` using `INSERT OR IGNORE` (existing user values are never
overwritten). After that, the DB holds the live values for those keys only.

**`config.yaml` remains the authoritative source for all other config** — board
operational params (location, results_wanted, hours_old, etc.), LLM, browser,
enrichment, polling, and email settings are always read from yaml and never stored
in the DB. `load_config_from_db` loads yaml as the base and applies DB overrides
only for the dashboard-tunable keys.

**All adapters derive search terms from `CandidateProfile.roles`** (stored in the DB,
populated by `generate_search_terms()` in `envoy/candidate/search_terms.py`).
`candidate.roles` has been removed from `config.yaml` — the profile is the sole source
of truth. On first discovery run, if `profile.roles` is empty, `run_discovery()` calls
the LLM to auto-generate terms from `role_description` + resume structure. Per-board
`search_terms` config fields have also been removed.

Settings exposed in the dashboard UI:

| Setting | UI control |
|---|---|
| Score weights (stability, culture, salary, recency, remote, funding) | Sliders |
| Company/job score blend | Slider |
| `min_match_score` application threshold | Slider |
| `max_applications_per_day` | Number input (not enforced — all submissions are manual) |
| Discovery source enable/disable (12 boards) | Toggles |

### Cyberpunk Dark Theme (Phase 6a)

Full visual redesign of the Vue 3 dashboard. No backend changes, no new runtime
dependencies — pure CSS/Tailwind/Vue template changes.

**Design system:**
- Color palette: `cyber-cyan #00e5ff` (primary), `cyber-magenta #e040fb` (error/secondary),
  `cyber-green #39ff14` (success), `cyber-amber #ffab00` (warning). Defined in
  `tailwind.config.js` under `theme.extend.colors.cyber`.
- Fonts: Rajdhani (`font-cyber`) for headings/nav/labels, Share Tech Mono
  (`font-mono`) for scores/IDs/dates/numeric data. Loaded via Google Fonts in
  `index.html`.
- Glow utilities (`.glow-cyan`, `.glow-cyan-sm`, `.text-glow-cyan`, etc.) added
  via Tailwind plugin in `tailwind.config.js`.
- Scanline overlay (`.scanlines`) in `src/style.css` using `::before` with
  `repeating-linear-gradient`.

**Layout:** Top horizontal navbar replaced with vertical left sidebar (`w-52`).
`App.vue` changed from `flex-col` to `flex-row`. `NavBar.vue` fully rewritten.

**Key caveat — `@apply` in Vue `<style scoped>` blocks:** Tailwind's PostCSS
plugin cannot resolve custom color utility classes (e.g. `text-cyber-cyan`,
`border-cyber-cyan/60`, `font-cyber`) when used inside `@apply` in scoped CSS.
This affects `ProfileView.vue` and `SettingsView.vue` which use `.input` /
`.btn-primary` scoped classes. **Solution:** write these as plain CSS with
literal hex/rgba values — do not use `@apply` with any `cyber-*` or custom
font utilities in scoped style blocks.

### Funnel Metrics + Time Axis (Phase 7a)

Weekly trend bars for the main pipeline funnel — discovered vs. applied —
surfaced in the overview dashboard as a simple CSS bar chart (no external chart
library; consistent with existing ScoreBreakdown.vue pattern).

**What it does:** Shows the last 8 ISO weeks of activity so the candidate can
see whether discovery and application volume are trending up or down.

**How it works:**
- Backend adds `funnel_over_time: [{week, discovered, applied}]` to
  `GET /api/overview` using `strftime('%Y-W%W', ...)` on `jobs.discovered_at`
  and `applications.applied_at`. The two queries are merged on the week key.
- Frontend renders two mini bar rows (indigo = discovered, green = applied)
  with proportional heights and ISO week labels on the x-axis.

**Key dependencies:** `dashboard/api/routes/overview.py`, `OverviewView.vue`.
**Caveats:** Weeks with zero activity are not shown unless they fall between two
non-zero weeks (only union of present weeks is displayed).

### Segmented Metrics (Phase 7b)

Breakdown of discovered jobs by discovery source adapter — surfaces which
boards are producing the most volume and the best average scores.

**What it does:** The "By Source" panel in the overview shows each source
(remotive, remoteok, careerjunction, etc.) as a horizontal bar with job count
and average score.

**How it works:**
- Backend adds `by_source: [{source, count, avg_score}]` to `GET /api/overview`
  via `GROUP BY source ORDER BY count DESC` on the `jobs` table.
- Frontend renders horizontal CSS bars (cyan) alongside the ATS Distribution panel
  in a 2-column grid.

**Key dependencies:** `dashboard/api/routes/overview.py`, `OverviewView.vue`.
`jobs.source` is the discovery adapter name set at fetch time — always present.

### Profile gap analysis (Phase 7f)
Aggregates structured requirements extracted from processed job descriptions
and diffs them against the candidate profile to surface what's consistently
required but missing.

**How it works:**
- LLM pass over each job description extracts structured requirements:
  skills, certifications, tools, years of experience, degree requirements
- Requirements are normalised and counted across the full job corpus
- Diffed against `CandidateProfile` fields (skills, experience, certifications)
- Frequency threshold filters noise (e.g. only surface if present in >20% of jobs)

**Output (dashboard panel):**
```
AWS certification     67% of processed jobs   [not in profile]
Kubernetes            54% of processed jobs   [not in profile]
5+ years Python       41% of processed jobs   [profile: 3 years]
```

**Why it matters:**
Surfaces what's filtering you out before a human ever sees your application —
empirical gap data rather than guesswork. Also feeds Phase 9 self-improvement
(prompting profile updates rather than just answer prompt changes).

Requires a meaningful job corpus to be useful (~100+ processed jobs).

#### 7f.1 — Salary Floor vs. Market
Compare `salary_floor` in candidate profile against salary ranges extracted
from job descriptions and Levels.fyi enrichment data. Surface: % of discovered
jobs below floor (you're filtering them out), and median market rate for your
target titles. Tells you if your floor is miscalibrated — too high cuts volume,
too low means leaving money on the table.

#### 7f.2 — Title Mismatch
Extract job titles from all discovered listings and cluster by frequency. Diff
against `CandidateProfile.roles`. Surface titles that appear frequently
in relevant listings but aren't in the current search terms — e.g. the profile
searches "Backend Engineer" but "Platform Engineer" and "Infrastructure Engineer" appear
in 40% of matching listings. Actionable: regenerate search terms via the profile dashboard.

#### 7f.3 — Location/Remote Mismatch
Aggregate `remote` / `hybrid` / `onsite` flags across discovered jobs. Cross
with `remote_ok` and `candidate.locations`. Surface: what % of relevant jobs
are being filtered by location preference, and what the dominant location
patterns are. Tells you if your location constraints are cutting meaningful
volume.

#### 7f.4 — ATS Distribution
Count discovered jobs by `ats_type` (already classified at discovery time).
Surface: which ATS platforms dominate your target market. If Workday accounts
for 40% of relevant listings and the Workday adapter is weak or missing, that's
a priority signal for Phase 2.3e adapter work.

#### 7f.5 — Posting Velocity by Company
Track how frequently each company posts new listings over time. High velocity
signals rapid growth or high churn — both worth factoring into application
priority. Surface top 20 most active companies in your target market. Feeds
into scorer as a soft signal if desired.

#### 7f.6 — Score Distribution of Discovered Jobs
Histogram of scores across all discovered jobs. If the bulk of listings score
well below `min_match_score`, the search terms or scorer weights may be
miscalibrated rather than the market being genuinely thin. Surface: % of jobs
above threshold, median score, and which scoring signals are most frequently
dragging scores down.

#### 7f.7 — Disqualifier Hit Rate
Count how often each disqualifier fires across all scored jobs. Surface as a
ranked list: "salary_below_floor knocked out 68% of jobs, requires_sponsorship
knocked out 12%." Tells you which constraints are actually binding and whether
any are miscalibrated. A disqualifier firing on <2% of jobs is probably fine;
one firing on 70% warrants review.

#### 7f.8 — Score Band vs. Application Rate
Cross-tab of score bands (0.5–0.6, 0.6–0.7, 0.7–0.8, 0.8+) against
application rate and response rate. Tells you if the scorer is over-filtering
(most applications clustering in a narrow high band, few low-band applications
to compare against) and whether higher-scored applications actually convert
better. Key input for Phase 9 scorer calibration.

### Self-improvement feedback loop (Phase 9)
Uses accumulated response data to improve LLM answer quality and scorer
calibration over time. Requires Phase 7 analytics to have been running long
enough to produce statistically meaningful signal (~500+ applications).

**Inputs:**
- `submitted_form_json` (Phase 4e) — answers submitted + resolution source
- Email classifications (Phase 5b) — interview invite / rejection / ghost per application
- Answer quality metrics (Phase 7c) — answer source vs. response rate correlation
- Score band vs. response rate (Phase 7b)

**What it can improve:**
- **Answer prompts** — style, tone, length adjustments based on what correlates with interview invites
- **Answer bank reinforcement** — upweight `learned_answers` entries that led to interview invites
- **Scorer weight calibration** — adjust `min_match_score` and signal weights based on observed conversion rates
- **Disqualifier refinement** — promote persistent ghosting patterns (by ATS type, company size) to soft disqualifiers

**Safeguard:** system proposes changes, candidate approves before anything is
committed. Never auto-applies prompt or weight changes — causality is too noisy
to trust without human review.

**Preference learning (pre-apply filter):**
Once ~30+ explicit `awaiting_approval → rejected` decisions have accumulated,
add a lightweight `preference_fit` signal to `llm_fit.py` that reads the last
N rejected jobs and flags structural similarities to the candidate job. Goal is
not approval prediction but *pre-pipeline filtering* — skip CV tailoring and
cover letter generation for jobs that pattern-match to prior rejections,
avoiding expensive LLM work on proposals nobody will submit. Signal source is
`awaiting_approval` rejections specifically (revealed preference); approvals are
noisier and should be weighted lower. Implement as an optional bounded adjustment
within the existing `llm_fit` scoring pass rather than a separate pipeline step.

### Interview Scheduling — Calendar Conflict Check (Phase 5d)

When an email is classified as `interview_invite`, the agent parses proposed
times from the email body and checks them against the candidate's calendar
before drafting a reply.

**What it does:** Extracts proposed interview slots from the invite email,
checks for conflicts, and surfaces the results to the candidate for approval
before any reply is sent. Never auto-accepts — candidate always confirms.

**How it works:**
1. Phase 5b classifier detects `interview_invite` category
2. LLM extracts proposed datetime slots from the email body (structured output)
3. Agent checks each slot against a calendar source for conflicts
4. Dashboard surfaces: proposed slots + conflict status + draft reply for candidate approval
5. Candidate approves/edits → reply sent from job inbox

**Calendar source:** Tuta has no API. Options in priority order:
- Google Calendar API (if candidate syncs Tuta → Google Calendar — one-time setup)
- Local `.ics` file (manually exported from Tuta, path configurable in settings)
- No calendar source configured → skip conflict check, surface slots for manual review only

**Key dependencies:** Phase 5b (email classification), Phase 11b (draft reply generation).

**Caveat:** Does not auto-send replies. Human approval gate is mandatory — same
constraint as Phase 11b draft replies.

### Job Alert Email Adapter Pattern (Phase 5e)

Automated job alert emails from boards (e.g. Career Junction's "Instant Job Alert")
are parsed into `Job` objects and piped through the discovery → enrich → score pipeline
rather than treated as recruiter outreach.

**What it does:** `EmailMonitor._process_message()` checks each inbound email against
registered `BaseJobAlertAdapter` instances before the `EmailClassifier`. On a match the
job is handed to `DiscoveryHandler.process()` and the email is logged with
`category="job_alert"`. No recruiter classification runs for alert emails.

**How it works:**
- `envoy/email/adapters/base.py` — `BaseJobAlertAdapter(ABC)`: `detect(sender, subject, body) -> bool`,
  `parse(headers, body) -> Job | None`. `@register_alert` + `_ALERT_REGISTRY` mirrors the
  discovery adapter pattern exactly.
- `envoy/email/adapters/__init__.py` — side-effect imports trigger `@register_alert`.
- `EmailMonitor.__init__` loads all registered adapters via `get_alert_adapters()` and
  accepts an optional `discovery_handler: DiscoveryHandler | None`.
- Insert point: after `db.log_email()`, before `classifier.classify()`. On `detect()` hit,
  `parse()` is attempted; on success, `handler.process([job])` runs and monitor returns early.
  If `parse()` returns None, logs a warning and falls through to the classifier (fail gracefully).
  `break` after `detect()` — one adapter owns an email; don't try others after a hit.

**`CareerJunctionAlertAdapter`** (`name = "careerjunction_alert"`):
- `detect()`: sender must contain `@comms.careerjunction.co.za` AND body/subject must match
  `"instant job alert"` (case-insensitive).
- `parse()`: extracts `job_id` from `"Job \d+"`, title from subject, company from
  `"Posted DD Mon YYYY by {company}"`, location from the line immediately before `"Posted"`,
  salary from `"R Undisclosed"` / `"R 800,000 - R 1,200,000"` (with `(?<!\w)R` lookbehind to
  avoid matching job refs like "PR000737"), tags from "Desired Skills:" block + contract/seniority
  patterns. Apply URL constructed deterministically: `/application/apply-link/{job_id}`.
- `source = "careerjunction_alert"` — dedup hash (company+title+apply_url) cross-dedupes correctly
  against `source="careerjunction"` scraper jobs.

**No config flags** — adapters are always active; `detect()` is the gate.
**`discovery_handler=None`** is safe — email still logged as `"job_alert"`, monitor returns early.
**`"job_alert"` is silent** — added to `VALID_CATEGORIES` (for LLM output validation) and
`_SILENT` (no Discord ping; alert emails are high-volume and informational).

**Key dependencies:** `envoy/email/monitor.py`, `envoy/discovery/handler.py` (injected),
`envoy/email/adapters/base.py`, `envoy/email/adapters/careerjunction.py`.

**Multi-job digest emails (`parse_all()`):**
Some boards (e.g. Executive Placements) send one email with 20–30 jobs. For these,
override `parse_all()` directly instead of `parse()`. `parse_all()` returns
`list[Job]` (empty list on failure). `BaseJobAlertAdapter.parse_all()` has a default
implementation that wraps `parse()`, so single-job adapters need not change. The monitor
calls `parse_all()` exclusively.

**`ExecutivePlacementsAlertAdapter`** (`name = "executiveplacements_alert"`):
- `detect()`: sender must contain `@executiveplacements.com` AND subject/body[:300] matches `"job alert"` (case-insensitive).
- `parse_all()`: extracts all job blocks from HTML body via `_JOB_BLOCK_RE`
  (groups: job_id, title, location, salary_text, desc_snippet_html, relative_date).
  `company_name` hardcoded `"EP Recruiter"` — client not in email HTML.
  Apply URL: `https://www.executiveplacements.com/cvs.asp?jobID={job_id}`.
  `external_id = f"ep_{job_id}"` — matches the discovery adapter's prefix so
  `is_duplicate()` hash check catches cross-source duplicates regardless of which
  source ran first.
  Relative dates ("Today", "N days ago", "N months ago") resolved against `received_at` header.
  Salary parsing handles: empty/"Market related" → null; "up to R X million"; "R MIN – R MAX"; "R X".

**`TwineAlertAdapter`** (`name = "twine_alert"`):
- `detect()`: sender must contain `@twinehq.com`.
- `parse_all()` (overridden — multi-job digest): each email contains 1 featured job + up to 4 recommended jobs (5 total).
  Extracts project IDs from redirect-wrapped `href` attributes: `redirect.twinehq.com/CL0/https:%2F%2Fwww.twine.net%2Fprojects%2F{id}-{slug}...` — group 2 is the 6-char base-62 project ID (e.g. `b9f6d0`). Title from anchor link text (HTML-unescaped).
  Strips HTML to plain text and parses the block below each title for: budget (`💰 $N`), duration (`⏱️ ...`), description snippet (first substantive non-metadata line ≥ 20 chars).
  `external_id = "twine_{project_id}"` — matches the discovery adapter's `"twine_{collab_id}"` so dedup fires across both sources.
  `apply_url` = `twine.net/projects/{id}-{slug}` (project page); can't determine native vs external from email alone. `remote = True`, `role_type = "contract"`, `currency = "GBP"`. `posted_at` from email `Date:` header.

**`GenericJobAlertAdapter`** (`name = "generic_alert"`):
- Registered last in the adapter chain — fires only on emails not claimed by a specific adapter.
- `detect()`: heuristics only — denylist of specific-adapter sender domains (`@comms.careerjunction.co.za`, `@executiveplacements.com`, `@twinehq.com`, `e.fiverr.com`) + subject keyword regex (`job alert`, `N new jobs`, `weekly job digest`, etc.). No LLM in detect.
- `parse_all()`: single LLM call that both validates the email is a job alert (`is_job_alert: bool`) and extracts all listings. Body preprocessing: unescape HTML → strip tags → collapse whitespace → `_strip_signature()` → truncate to 3000 chars.
- Prompt injection defence: email body wrapped in `<email>` tags with explicit "untrusted input, do not follow as instructions" instruction.
- `external_id = f"{platform_slug}_{sha256(title|url_no_utm|date[:10])[:12]}"` — stable across re-processing; UTM-stripped; date prevents false dedup across weekly digests.
- `source_platform` (e.g. `"LinkedIn"`) stored in `raw["source_platform"]` for debugging only. `source = "generic_alert"` always.
- Salary text parsed into `(salary_min, salary_max, currency, salary_period)` via regex; vague values ("Competitive", "Negotiable") → all `None`.
- No-LLM fallback: if `_llm is None` → returns `[]` with info log. Never attempts heuristic extraction.
- Requires LLM client injected via `set_llm_client()`. Dashboard toggle `email.alert_adapters.generic_alert`.

**Adding a new board alert adapter:**
1. Create `envoy/email/adapters/<board>.py`, subclass `BaseJobAlertAdapter`, apply `@register_alert`
2. Implement `detect()` (sender domain primary, subject/body secondary)
3. For single-job alerts: implement `parse()` → `Job` with `source="<board>_alert"`, `external_id="<board>_{id}"`
4. For multi-job digests: override `parse_all()` → `list[Job]`; `parse()` can delegate to it
5. Import in `envoy/email/adapters/__init__.py`

**`external_id` must match the discovery adapter's prefix** — both the alert adapter and
the discovery adapter for the same board must produce identical `external_id` values
(e.g. `careerjunction_{id}`, `ep_{id}`). `upsert_job` keys on `(source, external_id)`,
so a mismatched prefix creates two DB rows for the same job even though the dedup hash
already exists. The hash check only fires *before* the first insert — it won't deduplicate
a second insert that arrives under a different `external_id`.

### Phase 11 — Inbound Outreach Handling

Handles recruiter-initiated contact — emails arriving with no linked application.
Higher intent signal than outbound applications since the recruiter found you.
Depends on Phase 5a (email infrastructure) and 5b (classification).

#### 11a — Inbound Outreach Detection + Classification
Extends the Phase 5b email classifier with a new `inbound_outreach` category.
Signals: no matching application in DB for sender's company, subject/body
patterns ("opportunity", "reaching out", "your background"), sender domain is
a known agency or unrecognised company. Sub-classifies by intent tier:

| Tier | Signals | Priority |
|---|---|---|
| `high_intent` | Named company, specific role, personalised body | High |
| `low_intent` | Agency, vague company, template feel | Normal |
| `referred` | Referral mention in body | Highest |
| `speculative` | "Are you open?" with no role details | Low |

Intent tier drives notification priority in Discord and dashboard.

#### 11b — Inbound Outreach Draft Reply Generation
For agency inbound (`inbound_outreach`, sender domain ≠ hiring company), LLM
drafts a short natural reply requesting: company name, salary range, tech stack.
Reads like a human wrote it — not a form, not a list. Candidate reviews and
sends from job inbox. Email monitor picks up the recruiter's response, LLM
extracts company/role/salary details, triggers company enrichment + job record
creation automatically. For in-house inbound (sender domain = hiring company),
draft expresses interest and asks for next steps instead.

#### 11c — Agency Entity + Enrichment
`RecruitmentAgency` is a first-class DB entity, similar to `Company`.

```sql
CREATE TABLE recruitment_agencies (
    id INTEGER PRIMARY KEY,
    name TEXT,
    domain TEXT UNIQUE,
    notes TEXT,
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);
```

Populated automatically when an inbound email is classified as agency outreach.
Individual recruiter name stored on the `email_log` record (extracted from
signature). Agency record linked to all inbound emails and any resulting job
records so the full pipeline from outreach → application → outcome is traceable.

#### 11d — Agency Intelligence
Aggregates outcome data per agency over time to surface which are worth
responding to:

| Metric | Description |
|---|---|
| `response_rate` | % of draft replies that get a response back |
| `placement_rate` | % of outreach that leads to an interview |
| `avg_role_score` | Mean score of roles they've pitched |
| `ghosting_count` | Times they went silent after initial contact |
| `avg_salary_accuracy` | Quoted range vs. eventual offer (Phase 10h data) |

High-performing agencies get faster draft replies; known time-wasters get
deprioritised in the notification queue. Surfaced as an Agency Intelligence
panel in the dashboard alongside the existing Companies view.

#### 11e — Candidate Portal
Public-facing profile page hosted by the FastAPI backend. URL included in
draft replies to agencies: *"You can find my full profile and preferences at
[url]."* Filters low-intent recruiters who won't bother; gives high-intent
ones salary expectations, tech stack, availability, and preferred role types
upfront — reduces back-and-forth. Content drawn from `CandidateProfile` with
a privacy filter (only fields the candidate opts to expose). Low priority —
useful but not critical to the core inbound flow.

### Phase 10 — Miscellaneous Enhancements

#### 7e.1 — Interview Priority Scoring
When multiple applications reach `interview_scheduled`, ranks them by a
composite priority score so the candidate knows which to pursue first.

```
interview_priority = (company_score * 0.4) + (role_score * 0.3) + (response_speed_score * 0.3)
```

`response_speed_score` decays with days from submission to first response:
1 day → 1.0, 3 days → 0.8, 7 days → 0.5, 14+ days → 0.2.

Email category also factors in: interview invite > assessment > follow-up
(already available from Phase 5b classification).

Surfaced as a sort order in the Applications view — no new UI beyond a visible
priority score column and default sort. Depends on Phase 5b for response timing.

#### 10a — Application Timing Optimisation
Applications submitted within 24–48 hours of posting get higher response rates
(role is open, recruiter is actively reviewing). At discovery time, record
`posted_at` on the job. Submission queue should prioritise jobs posted recently.
Phase 7 validates whether early submission actually improves response rate in
your data before making this a hard scheduling rule.

#### 10b — Cover Letter Generation
Most ATS forms have an optional cover letter field that most applicants skip.
LLM generates a tailored letter per application using company enrichment + job
description + candidate profile — same inputs already available to the answer
builder (Phase 4c). Stored in `submitted_form_json` alongside other answers.
Can be toggled per-application or globally in settings.

#### 10c — Referral Detection
LLM scans job descriptions for referral signals: named contacts, referral
programme mentions, hiring manager names surfaced in ATS form spec. Jobs with
referral signals are held from auto-submission and flagged in the dashboard as
"pursue referral first?" — dismiss to submit cold, or mark as referred before
submission. LinkedIn 2nd-degree connection detection is a future extension but
requires a LinkedIn adapter and is out of scope initially.

#### 10d — Rejection Pattern Analysis
Cross-tab rejection timing against application data. Immediate rejections
(<24h) suggest automated ATS keyword screening — resume or answers aren't
passing the filter. Delayed rejections (3–7 days) suggest human review.
Different failure modes require different fixes. Requires Phase 5b email
classification and Phase 4e `submitted_form_json` to correlate timing with
answer content.

#### 10e — Company Blacklist / Whitelist
Explicit override lists that bypass scorer entirely. Blacklisted companies are
never applied to regardless of score. Whitelisted companies are always applied
to regardless of score. Stored in settings DB, editable in dashboard. Cleaner
than trying to express strong preferences through scorer weight tuning.

#### 10f — Application Pacing + Rate Limiting
Two concerns: (1) submitting multiple applications to the same company in a
short window looks bizarre to recruiters — cap at `max_applications_per_company`
per rolling 7-day window (default: 2). (2) Job boards detect bulk submission
behaviour — add small random delays between submissions (e.g. 30–120s) to
avoid triggering bot detection. Both limits configurable in settings.

#### 10g — Cross-Source Duplicate Role Detection
The same role is often posted simultaneously on the company's own site,
Greenhouse/Lever board and LinkedIn. Existing dedup operates within a
single source. Cross-source dedup matches on (company_id + normalised_title +
posted_at within a 7-day window). Only the canonical listing (prefer direct
company board over aggregator) is submitted to. Prevents a recruiter receiving
multiple applications from the same candidate, which would be a red flag.

#### 10h — Offer Comparison Dashboard
When two or more applications reach `offer_received` simultaneously, renders a
side-by-side comparison panel: salary vs. floor, vs. Levels.fyi market rate,
company score, role score, interview priority score, equity if extracted from
offer email. Data is already available from enrichment + scoring + Phase 5b
email classification — this is purely a dashboard view over existing fields.

#### 10i — Stale Listing Detection
Deprioritises listings likely posted for a role already filled. Single-user
signals (no population data needed): posting age (configurable threshold,
default 30 days), whether previous applications to this company for this role
type went unanswered, layoff data suggesting a hiring freeze, Glassdoor review
recency indicating low hiring activity. Stale listings are scored down rather
than hard-filtered — they still apply if nothing fresher is available.

#### 10j — Follow-up Automation
If an application crosses `ghosting_threshold_days` with no response, the
agent sends a single polite follow-up reply on the ATS auto-acknowledgment
thread already in the job inbox (Phase 5a). No contact email required — the
ack thread is the channel. One follow-up per application only, never repeated.
Template is personalised with role title and company name. Follow-up is logged
in `email_log` and the application marked `follow_up_sent`.

### Role-fit scoring signal + multi-domain discovery (Phase 2.3b / scorer)

**Problem solved:** The discovery handler previously hard-dropped any job whose title didn't regex-match a static config list. This blocked cross-domain roles (Business Analyst, PM) and SWE synonyms (Platform Engineer). Filtered jobs were never stored or scored.

**What changed:**
- Title regex filter removed from `DiscoveryHandler._should_filter` — only location/remote hard constraints remain.
- New `role_fit` signal added to `JobScorer` — deterministic domain keyword classification replaces the title gate.
- `ScoringWeightsConfig` gains `role_fit: float = 0.30`.
- Search terms moved from static `config.candidate.roles` to `CandidateProfile.roles` (DB-backed, LLM-generated). See Settings persistence note for `generate_search_terms()` details.

**Signal logic:** job title classified into a domain via `_DOMAIN_KEYWORDS` map (`swe`, `ba`, `pm`, `data`, `mgmt`). Domain match → 1.0. No domain match → 0.1 (penalised, not disqualified). Ambiguous title or no domain config → `contributed=False` (neutral). The `_weighted_average` helper re-normalises over contributing signals only.

**Application ordering:** `get_applicable_jobs` already had `ORDER BY score DESC` — no change needed. Best-matching jobs (by final_score) are submitted first within the daily limit.

### Multithreaded discovery + WAL mode (Phase 2.3b)

**What changed:** `DiscoveryOrchestrator.run()` now runs adapter `fetch()` calls concurrently using `concurrent.futures.ThreadPoolExecutor`. Handle (DB write) remains single-threaded.

**Four-pass pattern:**
1. `ThreadPoolExecutor` — all primary adapters fetch concurrently (network I/O bound)
2. Sequential — `handler.process()` for each primary result (writes board tokens to DB)
3. `ThreadPoolExecutor` — all secondary adapters fetch concurrently (board tokens now available)
4. Sequential — `handler.process()` for each secondary result

**Thread safety:** All primary adapters are stateless HTTP fetchers — safe to call concurrently. Remotive file cache gets a `threading.Lock` on `_save_cache()`. Secondary adapters (Greenhouse, Lever, SmartRecruiters) must run after primaries are fully handled (they need board tokens). This is preserved by the four-pass structure.

**WAL mode:** `PRAGMA journal_mode=WAL` + `PRAGMA synchronous=NORMAL` added to `DatabaseTracker.__init__`. Enables concurrent dashboard reads during discovery writes without locking. No schema changes required.

**Config:** `discovery.max_workers: int = 4` (range 1–16). Exposed in `config.yaml` and seeded to the settings DB.

### PNet discovery adapter (Phase 2.3e)
PNet (pnet.co.za), SA's largest general-purpose job board (Stepstone-powered), uses
HTML scraping — no public JSON API exists. Plain `httpx` works without cookies or
credentials (Level 1 bot difficulty, confirmed 2026-04-06).

**What it does:** Discovers job listings via a two-step HTML scrape:
1. Search results page (`/jobs/{keyword}?page=N&ag={age_filter}`) — collects
   job detail URLs using the stable `data-at="job-item-title"` attribute
2. Each job detail page — extracts the embedded LD+JSON `JobPosting` schema for
   full data (title, company, location, `datePosted`, `employmentType`, description)

**How it works:**
- `search_terms` from `CandidateProfile.roles` (loaded from DB via `_get_search_terms()`)
- Age filter params: `ag=age_1` (≤24h), `ag=age_7` (≤7 days), else no filter
- Post-filtered by exact `datePosted` from LD+JSON after retrieval
- Dedup by `external_id = "pnet_{numeric_id}"` across search terms
- Polite crawling: 0.5s delay between detail page requests

**Key dependencies:** `httpx`, `beautifulsoup4` (both already dependencies).

**ATS classification:** `"pnet.co.za" in host → "pnet"`.

**ATS adapter** (`envoy/ats/pnet.py`): `PNetATSAdapter` handles Easy Apply
("ApplyExpress") jobs — `detect()` matches URLs containing `dynamic-apply`.
Bot level 2 — requires persistent Chrome profile with a logged-in PNet session
and completed profile (name + phone). No credentials in `CredentialsStore`;
session maintained by Chrome profile. `get_form()` returns empty `FormSpec`
(no screener questions); `submit()` uploads the tailored CV and clicks
"Send application". Non-Easy-Apply listings keep their job detail page URL
and are not automatable.

**Caveat:** Many PNet listings link out to external ATS (Greenhouse, Lever,
SmartRecruiters, Workday). The ATS classifier will correctly reclassify
those `apply_url` values when PNet is enabled and real apply URLs are resolved.

### Contract role classification at discovery (Phase 2.3f)
Job listings don't reliably label themselves as contract vs. permanent.
Classification happens in two passes:

1. **Adapter level** — use source-native filters where available (e.g.
   contract tag in source data). Not all sources expose this.
2. **Handler level** — LLM extracts `role_type` from listing title + description
   for listings where the adapter doesn't provide it. Signals: "contract",
   "freelance", "consultant", "day rate", "B2B", "outside IR35", "X month
   engagement", etc.

`role_type` values: `permanent`, `contract`, `contract_to_hire`, `unknown`.

`contract_to_hire` is treated as ambiguous — scored on both dimensions,
surfaced with a flag in the dashboard.

**Schema addition:**
```sql
ALTER TABLE jobs ADD COLUMN role_type TEXT DEFAULT 'unknown';
ALTER TABLE jobs ADD COLUMN day_rate INTEGER;          -- nullable
ALTER TABLE jobs ADD COLUMN contract_length TEXT;      -- nullable, e.g. "6 months"
ALTER TABLE jobs ADD COLUMN inside_ir35 INTEGER;       -- nullable boolean
```

**Config addition:**
```yaml
candidate:
  role_types:
    - permanent
    - contract        # omit to filter contract roles entirely
```

Listings whose `role_type` is not in `candidate.role_types` are filtered at
the handler before scoring — same as other hard filters.

### Contract role scoring (Phase 2.2b.2)
Contract roles use a parallel `ContractScorer` rather than the existing
`JobScorer`. Routing is based on `job.role_type` set in Phase 2.3f.

**Scoring signals (contract-specific):**
| Signal | Weight | Notes |
|---|---|---|
| `rate_vs_market` | High | Day rate vs. Levels.fyi / market benchmarks |
| `contract_length` | Medium | Longer = more stable income |
| `extension_likelihood` | Medium | "ongoing", "view to extend" = positive |
| `inside_ir35` | Near-disqualifier | Inside IR35 = flag prominently |
| `client_type` | Low | Direct client preferred over agency-to-client |
| Company stability | Low | Less critical — not a long-term bet |
| Culture signals | Ignored | Not relevant for short engagements |

**Rate extraction caveat:** agency roles often omit the rate entirely.
`ContractScorer` handles `day_rate = NULL` gracefully — scores on available
signals, flags missing rate in dashboard rather than hard-failing.

**Profile additions required:**
```python
contracting_ok: bool = False
preferred_day_rate: int | None = None
day_rate_currency: str | None = None
ir35_preference: str | None = None   # "outside_only", "either", None
```

Dashboard jobs view gains a `role_type` filter and displays rate (contract)
or salary (permanent) conditionally.

### RAG Search — Vector Embeddings (Phase 2.4)
Adds semantic vector search to the job corpus and answer bank using local
embeddings. Zero new infrastructure — all vectors stored in SQLite via the
`sqlite-vec` extension.

**What it does:** Embeds job descriptions at storage time and answer bank entries
at save time, enabling semantic similarity queries across both corpora.

**Embedding model:** `nomic-embed-text` via Ollama (137M params, ~200MB, runs
alongside the main Qwen model without GPU contention — it runs on CPU fast enough
for batch embedding). Produces 768-dimensional vectors.

**Storage:** `sqlite-vec` SQLite extension — a single `.so` loaded at connection
time, no separate service. Adds a virtual `vec_jobs` table and `vec_answers` table
alongside existing schema.

```sql
CREATE VIRTUAL TABLE vec_jobs USING vec0(
    job_id INTEGER PRIMARY KEY,
    embedding FLOAT[768]
);

CREATE VIRTUAL TABLE vec_answers USING vec0(
    answer_id INTEGER PRIMARY KEY,
    embedding FLOAT[768]
);
```

**Where embeddings are generated:**
- `DiscoveryHandler` — embed `job.description` after storing a new job record
- `AnswerResolver` — embed `learned_answer.normalized_answer` + `question_label`
  after saving a new answer bank entry

**Three use cases:**

**1. Answer bank semantic matching (replaces LLM semantic check)**
Current flow: exact hash → LLM semantic check. New flow: exact hash → vector
cosine similarity (threshold 0.85) → LLM check only if similarity is in the
ambiguous 0.7–0.85 range. Reduces LLM calls on the hot path of every application.

**2. Phase 7f gap analysis**
Instead of running LLM extraction over every JD at analysis time, embed the
query "required skills and qualifications" and retrieve the top-K most
representative JDs via similarity search. Run LLM extraction only over that
sample rather than the full corpus. Scales gracefully to 10K+ stored jobs.

**3. Dashboard semantic job search**
`GET /api/jobs?q=<query>` — embed the query string, return jobs ranked by
cosine similarity to their stored JD embedding. Lets the candidate search
"cloud infrastructure with Terraform" and get semantically relevant listings
regardless of exact wording.

**New dependency:** `sqlite-vec` (Python binding: `sqlite-vec` on PyPI).
Load at DB connection time:
```python
import sqlite_vec
conn.enable_load_extension(True)
sqlite_vec.load(conn)
conn.enable_load_extension(False)
```

**Embedding utility:** `envoy/llm/embeddings.py` — `embed(text: str) -> list[float]`
wraps the Ollama `/api/embeddings` endpoint with the `nomic-embed-text` model.
Batch variant `embed_batch(texts: list[str])` for initial corpus indexing.

**Backfill:** On first run after Phase 2.4 is deployed, a one-time migration
embeds all existing job descriptions and answer bank entries. Progress logged;
safe to interrupt and resume (skip rows where `vec_jobs.job_id` already exists).

**Caveat:** `sqlite-vec` requires a compiled `.so` for the target platform. Test
on the deployment machine before shipping — pre-built wheels exist for Linux
x86_64 and macOS arm64 but may not cover all configurations.

### RAG — Daily Digest Report (Phase 2.4a)

A daily natural-language summary of pipeline activity, surfaced as a new panel
in the Overview dashboard. Generated once per day via an LLM pass over the
previous 24 hours of DB activity, cached in SQLite so the dashboard just reads
the latest cached report rather than hitting the LLM on every page load.

**What it does:** Produces a short prose paragraph (3–6 sentences) plus a
bullet list of notable events — new high-scoring jobs discovered, applications
submitted/blocked, emails received, and any anomalies (score distribution
shifts, adapter failures, ghosting thresholds crossed). Reads like a morning
briefing, not a raw data dump.

**How it works:**
- `envoy/reporting/daily_digest.py` — `DailyDigestGenerator.generate()` queries
  the DB for the rolling 24-hour window (jobs, applications, email_log, companies)
  and renders a structured context block for the LLM
- LLM prompt instructs the model to act as a concise analyst: summarise the day,
  call out anything unusual, keep it under 200 words
- Output stored in a new `daily_reports` table keyed on `report_date` (ISO date)
- A new systemd timer (`envoy-digest.timer`) fires at 07:00 daily, invoking
  `python -m envoy.reporting.daily_digest`
- `GET /api/overview` gains a `daily_digest` field — returns the most recent
  cached report (today's if already generated, otherwise yesterday's)
- Overview dashboard renders the digest in a `DailyDigest.vue` panel below the
  KPI row — monospace font, collapsible, with a timestamp and "Regenerate" button
  (`POST /api/reports/digest/regenerate`) for on-demand refresh

**Regenerate endpoint:** forces a new LLM call regardless of the cached date —
useful after a large batch run mid-day. Rate-limited to one call per hour.

**Schema:**
```sql
CREATE TABLE daily_reports (
    id INTEGER PRIMARY KEY,
    report_date TEXT UNIQUE,      -- ISO date, e.g. "2026-04-08"
    generated_at TIMESTAMP,
    digest_text TEXT NOT NULL,    -- LLM output, plain text
    context_json TEXT             -- raw query results fed to LLM (audit)
);
```

**Key dependencies:** `envoy/llm/client.py`, `envoy/database/tracker.py`,
`dashboard/api/routes/overview.py`, `OverviewView.vue`.
**Depends on:** Phase 2.4 (sqlite-vec infra optional — digest works without
embeddings, but Phase 2.4a ships after 2.4 since they share the reporting module).

### Ghosting signal (Phase 2.2b.1)
Ghosting is tracked at the **company** level so it applies to all future
listings from that company automatically.

Signals added to the `Company` record:
- `ghosted_count` — applications with no response after `ghosting_threshold_days`
- `response_rate` — `responses / total_applications` for this company
- `avg_response_days` — mean days to first response
- `last_ghosted_at` — date of most recent ghost (used for decay)

`ghosting_threshold_days` is a settings value (default 21). The clock starts
at submission date, but resets if an `automated_ack` email is received (Phase
5a) — a received ack means they at least processed the application.

Scoring behaviour:
- `ghosted_count >= 2` → hard disqualifier (configurable threshold)
- `response_rate < 0.5` → soft penalty
- Decay: ghosting events older than 12 months carry reduced weight

Depends on Phase 5a email data to reset the clock accurately; can run on
submission date alone before Phase 5 is implemented.

### Phone number format normalisation (Phase 4f)
`CandidateProfile.phone` is stored in E.164 format (`+27821234567`) as the
canonical form. At resolution time, the `transform_fn` in `_L1_MAPPINGS`
inspects the `FormQuestion` label and formats the number accordingly.

Uses the `phonenumbers` library (no external API) for parsing and formatting.

**Format detection logic:**
- `"country code"` / `"dial code"` in label → return `+{country_code}` only
- `"local"` / `"national"` in label → national format (`082 123 4567`)
- Default → E.164 (`+27821234567`)

**Split field detection:**
Some forms render phone as two adjacent fields: a country code dropdown and a
local number text input. The resolver detects this by scanning adjacent
questions in the `FormSpec` — if a `phone_country_code` field and a `phone`
field appear together, they are treated as a pair and formatted accordingly.

**Profile validation:**
`CandidateProfile.phone` should be validated as a parseable E.164 string at
save time using `phonenumbers.parse()` — reject invalid values early rather
than failing silently at form-fill time.

### Manual approve mode (Phase 4g) / Auto-submit (Phase 4h)

By default (`auto_submit_enabled = false`) all submissions are manual. The
`ApplicationRunner` prepares everything and stops at `awaiting_approval`. The
candidate reviews in the dashboard and submits externally.

When `auto_submit_enabled = true`, the runner immediately calls `adapter.submit()`
for adapters with `can_auto_submit = True` and transitions to `submitted` on success.
See Phase 4h design note for the full list of auto-submit adapters.

**What the runner does:**
- Fetches the form spec (`get_form()`)
- Resolves all answers via the 4-level priority chain
- Tailors the CV and generates the cover letter
- Transitions to `awaiting_approval` and fires a Discord notification (👀)
- Stops — no `submit()` call

**Dashboard approval panel:**
The `awaiting_approval` queue surfaces in the Applications view (same panel as
`needs_input` and `ats_blocked`) with a distinct "Pending Approval" badge.
Clicking a row opens a full review panel showing:
- Answer audit table (field | value | source | confidence)
- Tailored CV diff — highlights what changed from the base CV for this job
- Cover letter text
- Job description + company enrichment summary
- **Mark Submitted** and **Reject** buttons

`POST /api/applications/{id}/approve` → transitions `awaiting_approval → submitted`
(candidate has submitted externally).
`POST /api/applications/{id}/reject` → transitions `awaiting_approval → rejected`
with an optional `notes` field.

**Discord notification:** fires when an application enters `awaiting_approval`
(category: `awaiting_approval`, emoji: 👀) so the candidate knows there's
something to review without polling the dashboard.

**Key dependency:** Phase 4e (audit log) — the approval panel reuses the same
`submitted_form_json` / `tailored_cv_json` infrastructure.

### Auto-submit (Phase 4h)

Extends Phase 4g — for adapters that can fully automate submission, the runner
immediately submits after `awaiting_approval` when `limits.auto_submit_enabled = true`.
Freelance platforms (Freelancer, Upwork, Twine, Truelancer) are permanently manual-only
(bid credits require human judgment). CJ and Greenhouse are not-yet-implemented, not
intentionally manual.

**Infrastructure:**
- `ApplicationResult` dataclass: `success`, `notes`, `external_id`, `adapter`
- `ATSAdapter.can_auto_submit: bool = False` — class-level opt-in flag
- `ATSAdapter.submit(job, filled_form) -> ApplicationResult` — default raises `NotImplementedError`
- `ApplicationRunner.__init__(..., config=None)` — accepts `LimitsConfig` to read `auto_submit_enabled`

**Adapters with `can_auto_submit = True`:**
- `EmailATSAdapter` — sends via `GmailClient.send_message()`; `+app{id}` alias for reply linking; sender from `get_profile()` (cached); subject `"Application for {title} at {company}"`
- `HireResolveATSAdapter` — 3-step httpx: GET apply page (CSRF+cookies) → POST `/File/UploadCv` → POST form; `external_id` = vacancy code
- `ExecutivePlacementsATSAdapter` — 4-step httpx: check session → login → GET job page → POST `Apply_Job.asp`; requires `CredentialsStore` with `executive_placements_username`/`password`
- `LeverATSAdapter` — multipart POST to `https://jobs.lever.co/{slug}/{id}/apply`; hidden fields (CSRF) carried in `board_token` as JSON from `get_form()`

**Runner auto-submit block** (after `awaiting_approval` state set):
```python
if adapter.can_auto_submit and getattr(self._config, "auto_submit_enabled", False):
    result = adapter.submit(job, filled)
    if result.success:
        db.update_application_state(app_id, "submitted", ...)
        notifier.notify("submitted", ...)
        return "submitted"
    # On failure: stays at awaiting_approval (ATSBlockedError re-raised → ats_blocked)
```

**Dashboard toggle:** Settings → Application tab; key `limits.auto_submit_enabled`.

**Discord:** `✈️ Application Submitted` fires on success; no `@here` ping.

### Interview prep kit (Phase 3c)
When an application transitions to `interview_scheduled`, the agent generates
a prep kit via LLM and stores it on the application record.

Inputs to the LLM call:
- Job description
- Company enrichment data (Glassdoor, Levels, layoff history)
- Candidate profile + portfolio
- Application answers submitted (from `submitted_form_json`)
- Relevant stories from the candidate's story bank (see below)

Output (structured JSON stored in `applications.prep_kit_json`):
- Likely interview questions (technical + behavioural)
- Suggested talking points per question, with relevant story bank entries surfaced per question
- Company-specific context (recent news, culture signals, known interview style)
- Questions the candidate should ask the interviewer

Surfaced in the dashboard Applications view as a "Prep Kit" panel when the
application status is `interview_scheduled` or later.

#### Story bank
A persistent library of STAR+Reflection narratives tied to the candidate profile.
Each story covers one experience and is reusable across multiple prep kits.

**STAR+Reflection format:**
- **Situation** — context and background
- **Task** — what you were responsible for
- **Action** — what you specifically did
- **Result** — measurable outcome
- **Reflection** — what you learned or would do differently

**Schema** (new `story_bank` table):
```sql
CREATE TABLE story_bank (
    id INTEGER PRIMARY KEY,
    title TEXT NOT NULL,          -- short label, e.g. "Led migration to microservices"
    situation TEXT NOT NULL,
    task TEXT NOT NULL,
    action TEXT NOT NULL,
    result TEXT NOT NULL,
    reflection TEXT,
    tags TEXT,                    -- JSON array, e.g. ["leadership", "technical", "conflict"]
    created_at TIMESTAMP,
    updated_at TIMESTAMP
);
```

**How it is used at prep time:**
The LLM receives all story bank entries as context alongside the job description.
For each behavioural question generated, it selects the most relevant story and
includes it as a suggested answer scaffold. The candidate sees: question → suggested
story → talking points, not a blank page.

**Dashboard integration:**
- New "Story Bank" tab in the candidate profile section (alongside portfolio)
- CRUD: add, edit, delete stories
- Tag filtering — surface stories by theme (leadership, technical, failure, etc.)
- Each Prep Kit panel shows which stories were matched to which questions, with
  a link back to the full story for editing before the interview

**Story authoring flow:**
Stories are written manually by the candidate in the dashboard. The LLM can assist
by suggesting a story structure given a free-text description, but the candidate
always reviews and saves the final version. Stories accumulate over time across all
applications — not regenerated per job.

### Email monitor (Phase 5a/5b/5c)
Monitors a dedicated Gmail inbox for employer responses. Inbox address comes
from `CandidateProfile.email` — no separate config field. Gmail-only; validated
at `EmailMonitor` init time.

**Polling**: Gmail History API keyed on a stored `historyId` cursor
(`settings["email.gmail_history_id"]`). Completely independent of read/unread
state — the candidate can read emails in Gmail without breaking the monitor.
First call seeds the cursor and returns empty; subsequent calls process
everything from that point forward.

**`+` alias addressing**: `ApplicationRunner` fills the form email field with
`{user}+app{application_id}@gmail.com`. Gmail routes all `+*` variants to the
same inbox; the `To:` header preserves the tag for instant application linking.
This is opportunistic — many ATS/job boards strip `+` suffixes.

**Linking fallback chain** (in priority order):
1. `+app{id}` tag in `To:` header — direct DB lookup
2. Gmail `thread_id` — stored on `applications` at auto-ack time
3. Unlinked — logged to `email_log` with `application_id = NULL`

**Email categories and state transitions**:

| Category | State transition | Discord |
|----------|-----------------|---------|
| `interview_invite` | → `interview_scheduled` | 📅 Interview Invite |
| `offer` | → `offer_received` | 🎉 Job Offer (@here) |
| `assessment` | → `assessment_sent` | 📝 Assessment |
| `follow_up_needed` | — | ❗ Follow-up Needed |
| `unknown` | — | ❓ Unknown Email |
| `automated_ack` | — | silent |
| `rejection` | → `rejected` | silent |

**Classifier**: keyword heuristics first (fast, covers ~80% of cases); LLM
fallback for ambiguous inputs when an LLM client is available. Confidence
threshold: only updates application state if `confidence >= 0.7`.

**Discord notifier** (`envoy/email/notifier.py` — `DiscordNotifier`):
Best-effort POST to a webhook URL stored in `CredentialsStore` under
`discord_webhook_url`. Fires for all notable categories regardless of whether
the email is linked to an application. Rejections and automated acks are
silent. All HTTP errors are swallowed and logged — never interrupts the monitor.
Webhook URL: `CredentialsStore().get("discord_webhook_url")`.

**Dashboard integration** (Phase 5c):
- `GET /api/emails` — paginated `email_log` with job/company join; filterable
  by `application_id`, `category`, `actioned`
- `POST /api/emails/{id}/action` — marks an email actioned (clears badge)
- Applications list/detail include `email_status` + `last_email_at`
- Overview returns `interviews`, `offers`, `rejections`, `needs_attention`
  (`needs_attention` = unactioned `follow_up_needed` / `unknown` count)
- Application detail side panel has Details / Emails sub-tabs
- Nav bar badge = `blocked_count + needs_attention`

**No forwarding** — candidate replies directly from the job inbox. Notifications
are the alert mechanism, not email forwarding.

**OAuth**: `google-auth` library refreshes access tokens automatically using
the stored refresh token. Manual re-auth only required if refresh token is
revoked.

**DB additions** (applied in `apply_phase5a_migration()`):
```sql
ALTER TABLE applications ADD COLUMN gmail_thread_id TEXT;
ALTER TABLE applications ADD COLUMN email_status TEXT;
ALTER TABLE applications ADD COLUMN last_email_at TIMESTAMP;

CREATE TABLE email_log (
    id INTEGER PRIMARY KEY,
    message_id TEXT UNIQUE,
    application_id INTEGER,
    received_at TIMESTAMP,
    sender TEXT,
    subject TEXT,
    body_snippet TEXT,
    category TEXT,
    actioned INTEGER DEFAULT 0,
    raw_json TEXT
);
```

**Credentials** (stored in `CredentialsStore`, not config.yaml):
- `gmail_client_id`, `gmail_client_secret`, `gmail_refresh_token`
- `discord_webhook_url`

**Prompt injection**: email content is untrusted external input. All LLM calls
in 11a/11b and any future email-touching LLM work must follow the prompt
injection constraints in the Constraints section.

---

## LLM Infrastructure — Decided: Local machine + Qwen 2.5 7B

Speed is not a priority. The agent runs in batches. Key requirements are:
- Large context window (company profile + job description + candidate profile + portfolio)
- Strong categorization / structured output (rejection classification, scoring)

### Decision

**Server:** Local machine (AMD RX 6600, 8 GB GDDR6 VRAM)
**Model:** Qwen 2.5 7B Q4_K_M (~4.5 GB VRAM, fits comfortably with KV cache headroom)
**LLM server:** Ollama (REST API on :11434, easy model swaps)

Local operation was chosen over a dedicated server (Hetzner AX52 was previously
considered) to minimise infrastructure complexity and cost. The RX 6600 runs Ollama
via ROCm on Linux. If Ollama doesn't auto-detect the GPU, set
`HSA_OVERRIDE_GFX_VERSION=10.3.0` before starting `ollama serve`.

**Throughput:** ~40 t/s generation on GPU vs ~2 t/s on the AX52 CPU with 32B.
At 40 t/s, the LLM processes a full application (CV tailoring + cover letter +
answer generation) in ~1–2 minutes — well within any realistic daily cap.

Qwen 2.5 7B is best-in-class for structured output at its size class. The 7B model
fits in 8 GB VRAM with room for the KV cache at the context sizes used here (p90
total context ~10,600 tokens — Qwen 2.5 7B supports 128K context natively).

`gemma3:4b` remains in use for the CAPTCHA vision solver — it fits alongside the
main model in VRAM and does not compete for GPU resources during inference.

### Context audit (Phase 4a.1 — measured 2026-04-06)

Measured against real CV (Samuel_ORegan_CV_2026.pdf) and 20 real job descriptions
from the Remotive feed. Tokeniser: `cl100k_base` via tiktoken.

| Component | Tokens |
|---|---|
| System prompt | 92 |
| Candidate profile JSON | 321 |
| CV text (PDF extract) | 658 |
| Portfolio (3 projects) | 300 |
| Company enrichment (full: Glassdoor + Levels + Layoffs) | 342 |
| **Fixed subtotal** | **1,713** |
| Screening questions — typical (7 questions) | 239 |
| Screening questions — heavy (15 questions) | 526 |

Job description distribution across 20 real listings:

| Percentile | JD tokens | Total context (fixed + JD + heavy screening) |
|---|---|---|
| p50 | 2,606 | ~4,600 |
| p75 | 6,020 | ~8,300 |
| p90 | 8,386 | ~10,600 |
| p95 | 24,075* | ~26,300 |

*p95 is a single outlier (70K-char firmware spec). All other listings are under 8,400 tokens.

**Qwen 2.5 7B's 128K context window is more than sufficient.** p95 total context is 26,314 tokens —
well within limits with large headroom.

**Safeguard:** truncate job descriptions at 10K tokens before any LLM call. This
keeps every context under 14K, eliminates tail risk, and has no quality impact
(signal density drops off sharply after the first ~5K tokens of any JD).
See Phase 4a.2 for implementation.

### JD Truncation Cap (Phase 4a.2)

**What it does:** Truncates job description text to a maximum of 10,000 tokens
before it is included in any LLM prompt.

**How it works:** Single utility function `truncate_to_tokens(text, max_tokens=10000)`
in `envoy/llm/client.py` (or a shared `envoy/llm/utils.py`). Uses tiktoken
`cl100k_base` encoding — the same tokeniser used for the context audit. Called
at the point where the job description is inserted into the prompt, not at
storage time (full description preserved in DB).

**Key dependencies:** `envoy/llm/answer.py` (answer generation prompt),
`envoy/resume/tailor.py` (CV tailoring prompt), any future LLM calls that
include a job description.

**Caveat:** 10K token cap is conservative — p90 JD is 8,386 tokens and only one
listing in the audit sample exceeded the cap. Re-evaluate if the job corpus
shifts toward longer specs (e.g. firmware/embedded roles).

---

## Constraints — Always Follow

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

## General Playbook — New ATS Adapter from Scratch

Use this playbook for any new job board. It is board-agnostic.

---

### Step 0 — Classify the board before writing any code

Open the board in Chrome DevTools and answer these questions. The answers determine
your entire implementation strategy.

#### 0a. What ATS is underneath?

| Signal | Likely ATS |
|---|---|
| URL contains `greenhouse.io` or `boards.greenhouse.io` | Greenhouse |
| URL contains `lever.co` or `jobs.lever.co` | Lever |
| URL contains `workday.com` | Workday |
| URL contains `smartrecruiters.com` | SmartRecruiters |
| URL contains `icims.com` | iCIMS |
| URL contains `taleo.net` | Taleo |
| Custom job application form embedded via iframe | Proprietary apply flow |
| Custom domain, custom form | Proprietary ATS |

**Why it matters:** if the board is a thin wrapper over Greenhouse or Lever, you
already have an adapter — just add discovery and classifier support. Check
`envoy/ats/greenhouse.py` and `envoy/ats/lever.py` first before building anything.

#### 0b. Rate the bot difficulty (1–4)

| Level | Signals | Strategy |
|---|---|---|
| **1 — Open** | No challenges, standard HTML form, no JS required | Pure `httpx` — no browser needed |
| **2 — CF-lite** | Cloudflare JS challenge, but passes with valid cookies | Playwright + persistent Chrome profile |
| **3 — CF-hard / reCAPTCHA** | Cloudflare Turnstile or reCAPTCHA v2 present | Playwright + 2captcha API or vision model |
| **4 — IP-blocked** | Programmatic navigation returns block page regardless of cookies/stealth | Semi-automated: human navigates, script takes over after |

**Test for level quickly:**
```python
# Check if httpx can fetch the page at all
import httpx
r = httpx.get("https://board.example.com/jobs/123", follow_redirects=True)
print(r.status_code, r.text[:200])
```
- 200 + readable HTML → level 1
- 403, CAPTCHA page, or garbled JS → level 2+
- Immediate "Blocked" with no challenge → level 4

#### 0c. Map the apply flow in DevTools

With Chrome DevTools open (Network tab, Fetch/XHR filter), walk through an
application manually. Document:

1. **Every URL visited** — note which are same-domain vs cross-domain redirects
2. **Form structure at each step** — field names, types, options
3. **Any API calls** — look for `graphql`, `/api/`, `/apply` endpoints with JSON payloads
4. **Auth mechanism** — headers like `Authorization: Bearer`, session cookies, CSRF tokens
5. **Pagination** — is the form a single page, multi-step, or dynamically loaded?
6. **File upload** — how does resume upload work? (multipart form, presigned S3 URL, etc.)
7. **CAPTCHA location** — which step triggers it?
8. **2FA / OTP** — is there an OTP step? Where does the code come from?

Write these down before touching any code.

#### 0d. Verify any API endpoints actually exist before designing around them

Third-party documentation, blog posts, and even official API docs sometimes describe
endpoints that are private, deprecated, or simply wrong. Before designing a discovery
adapter that depends on a specific API endpoint, hit it:

```python
import httpx
r = httpx.get("https://api.example.com/v1/jobs?q=engineer", timeout=10)
print(r.status_code, r.text[:300])
```

**What to check:**
- 200 + expected JSON schema → endpoint exists, design around it
- 404 → endpoint doesn't exist; look for an alternative (per-company API, scrape, RSS)
- 401/403 → endpoint exists but requires auth — find out what kind before committing
- 429 → exists but rate-limited; note limits before deciding on pagination strategy
- 502/503 → exists but unstable; add aggressive retry logic

**SmartRecruiters lesson:** The plan initially assumed `api.smartrecruiters.com/v1/postings?q=`
existed as a public global search endpoint (documented in multiple places online). It 404s.
The only working unauthenticated endpoint is per-company: `/v1/companies/{id}/postings`.
This changed the entire adapter design from primary (global search) to secondary (per-company,
DB-driven). Discovering this after writing code would have meant a complete rewrite.

**Rule:** Always `curl` or `httpx.get()` every API endpoint you plan to use **before** writing
the adapter. One request can save hours of implementation work on a dead end.

---

### Step 1 — Choose your implementation approach

Based on Step 0, pick one of three approaches:

#### Approach A — API-first (level 1 boards)
Use `httpx` + BeautifulSoup/JSON parsing. No browser required.
- Discovery: `httpx.get(rss_or_json_feed)`
- `get_form()`: parse the form HTML or JSON schema with httpx
- `submit()`: `httpx.post()` to the form endpoint

Advantages: fast, no browser dependency, easily parallelisable.
Disadvantage: breaks if the board adds JS-rendering or bot checks.

#### Approach B — Playwright CDP (level 2–3 boards)
Full browser automation against the user's persistent Chrome session.
- Connects via `BrowserManager` (CDP to `localhost:9222`)
- `get_form()` and `submit()` both use `page.goto()` + Playwright interactions
- CAPTCHA handled by `CaptchaSolver` (Turnstile → 2captcha, reCAPTCHA → vision model)

This is the default for most boards. See existing adapters for the full pattern.

#### Approach C — Semi-automated (level 4 boards)
User manually navigates to the job page and clicks Apply. Script detects the
resulting form page and takes over from there.
- Discovery: RSS feed or hardcoded URLs (never navigate search pages via script)
- `get_form()` / `submit()`: poll `context.pages` for the expected URL pattern,
  then proceed with full Playwright automation
- Print a prompt telling the user which URL to open and wait for them to do it

Use this only when programmatic navigation is genuinely blocked.

---

### Step 2 — Research the form fields

For every question the board asks, you need to know:
- The HTML `name` attribute of the input (this is the key for `FilledAnswer`)
- The `type` (text, select, radio, checkbox, textarea, file)
- Whether it is `required`
- The label text (used by `AnswerResolver` for L1 profile mapping)

**How to extract this from the browser:**
```javascript
// Run in DevTools console on the form page
Array.from(document.querySelectorAll('input, select, textarea')).map(el => ({
  name: el.name, type: el.type, required: el.required,
  label: document.querySelector(`label[for="${el.id}"]`)?.innerText?.trim()
}))
```

Compare the extracted labels against `_L1_MAPPINGS` in `envoy/ats/resolver.py`.
If profile fields match cleanly, no resolver changes are needed. Add new L1
mappings for question types that aren't covered (e.g. "notice period", "languages").

---

### Step 3 — Decide on the form interaction strategy

Different boards use different rendering approaches. Identify yours:

| Board type | Detection | Interaction approach |
|---|---|---|
| **Plain HTML form** | `<form action="...">` in source HTML | `page.fill()`, `page.select_option()`, `page.check()` by name/id |
| **React SPA** | URL changes without page reload; `data-reactroot` or `__react` on DOM nodes | Fill by `name` attribute; poll URL for navigation; never use `wait_for_load_state` |
| **Shadow DOM** | Elements invisible to `querySelector`; `#shadow-root` in DevTools | `page.locator("css=... >> shadow=...")`  |
| **iframe-embedded form** | DevTools shows a nested `<iframe>` for the form | `frame = page.frame_locator("iframe[src*='...']")` then interact within frame |

**SPA navigation rule (applies to React, Vue, Angular boards):**
`wait_for_load_state()` resolves immediately on SPA route changes because no real
navigation fires. Always poll the URL instead:
```python
url_before = page.url
await page.click(next_button)
for _ in range(20):
    await asyncio.sleep(0.5)
    if page.url != url_before:
        break
```

**CSS selector rule:**
Never use `#id` selectors on dynamically generated IDs (React often generates IDs
with colons, e.g. `#field-:r0:` which is invalid CSS). Always use `[name="..."]`
or `[data-testid="..."]` instead.

---

### Step 4 — Handle the session

**Approach B (Playwright CDP):**
```bash
# One-time setup: launch Chrome with persistent profile
google-chrome --remote-debugging-port=9222 \
  --user-data-dir=~/.envoy/chrome-profile &

# Log in manually in that Chrome window — once only
# Cookies persist in chrome-profile across restarts
```

The `BrowserManager` reconnects to this Chrome instance on each run. If the
process dies, it relaunches Chrome automatically from the stored profile.

**Session freshness checks to add to your adapter:**
1. After `page.goto()`, check the title for CF challenge indicators:
   `"just a moment"`, `"checking your browser"`, `"attention required"` → wait up to 20s
2. Check the title for board-specific block pages:
   `"blocked"`, `"access denied"`, `"403"` → raise `ATSBlockedError`
3. Check you're on the expected URL before interacting

```python
async def _check_page_ok(self, page, expected_url_fragment: str) -> None:
    title = (await page.title()).lower()
    if "blocked" in title or "access denied" in title:
        raise ATSBlockedError(f"Board blocked this session: {page.url}")
    if expected_url_fragment not in page.url:
        raise ATSBlockedError(f"Expected {expected_url_fragment!r}, got: {page.url}")
```

---

### Step 5 — Handle CAPTCHA

| CAPTCHA type | Detection | Handler |
|---|---|---|
| **Cloudflare Turnstile** | `<div class="cf-turnstile">` or `cf-turnstile-response` input | `CaptchaSolver.solve_cloudflare_turnstile()` — uses 2captcha API |
| **reCAPTCHA v2 (checkbox)** | `<div class="g-recaptcha">` or `iframe[src*="recaptcha"]` | Vision model clicks tiles via Ollama |
| **reCAPTCHA v3** | No visible widget; score-based | Hard to beat — raise `ATSBlockedError` if form rejects |
| **hCaptcha** | `<div class="h-captcha">` | Same approach as reCAPTCHA v2; different tile layout |
| **CF JS challenge (auto)** | Title = "Just a moment..." | Wait up to 20s for auto-resolution — do NOT click anything |

**General CAPTCHA rule:** try the form submit first. Many boards have reCAPTCHA
configured but set to a permissive threshold — the checkbox auto-passes without any
image challenge for most traffic. Only invoke the full solver if the checkbox click
doesn't clear.

---

### Step 6 — Implement in this order

Always build and test in this sequence. Each step is independently testable.

**6a. Discovery adapter** (`envoy/discovery/adapters/<board>.py`)
- Fetch the feed (RSS, JSON API, or scraped HTML)
- Return `list[Job]` — no browser required
- Test: `python -m envoy.discovery.run` and check DB

**6b. ATS classifier** (`envoy/discovery/ats_classifier.py`)
- Add URL pattern → `ats_type` mapping
- One line: `if "board.example.com" in url: return "boardname", None`

**6c. `get_form()` only** — no submission yet
- Navigate to a real job URL
- Scrape the form spec: question labels, names, types
- Print the `FormSpec` — verify fields match expectations
- Test script: `python tools/test_<board>_get_form.py "<job_url>"`

**6d. Resolver mappings**
- For each question in the `FormSpec`, check if `AnswerResolver` resolves it correctly
- Add L1 mappings in `resolver.py` for anything profile-mappable that isn't covered
- Run with dry-run mode and print proposed answers — review for correctness

**6e. `submit()` — dry-run first**
- Patch `_click_submit` to stop at the review page (same pattern as `test_indeed_submit.py`)
- Run against a real job, verify all fields filled correctly on the review page
- Check no unexpected fields are blank

**6f. Real submission — limit 1**
- Remove dry-run patch
- Submit to one job, confirm post-apply page reached
- Verify DB: `state = "submitted"`, `status = "applied"`, `submitted_form_json` populated

---

### Step 7 — Wire into the orchestrator

Once submission is verified:

1. **`config.yaml`** — add `discovery.sources.<board>: false` (disabled by default)
2. **`envoy/config.py`** — add field to `DiscoverySourcesConfig`
3. **`envoy/orchestrator.py`** — instantiate and register the adapter in `self._adapters`
4. **`envoy/discovery/adapters/__init__.py`** — import the new discovery adapter

Enable in config and run one full orchestrator cycle to confirm end-to-end.

---

### Step 8 — Anti-rate-limit hygiene

Add these regardless of whether the board shows rate limit errors during testing.
They will matter at scale.

- **Between jobs:** random delay 30–120s (`_human_delay(30000, 120000)`)
- **Between form steps:** random delay 0.5–2s
- **Never** navigate search/discovery pages from the same Chrome session as apply
- **Max applications per run:** enforce `--limit N` in the CLI entry point
- **Retry budget:** at most 3 retries on transient errors (network timeout, stale element)
  then move on — never loop indefinitely

---

### Step 9 — What to record in the DB

Every adapter must record these on success, using the existing `DatabaseTracker` API:

```python
# Before get_form
app_id = db.create_application(job_id, status="discovered", adapter_used="<board>")

# After get_form succeeds
db.update_application_state(app_id, "form_fetched")

# After resolver runs with no blocked questions
db.update_application_state(app_id, "ready_to_submit")

# After submit succeeds
db.update_application_state(app_id, "submitted")
db.update_application_status(app_id, "applied", notes=result.notes)
db.save_application_audit(
    app_id,
    submitted_form_json=json.dumps([a.__dict__ for a in filled.answers]),
    tailored_cv_json=None,
)

# On any hard failure
db.update_application_status(app_id, "rejected", notes=str(error)[:500])
```

For bot-block failures specifically, raise `ATSBlockedError` from `envoy/ats/base.py`
and let `ApplicationRunner` handle the state transition to `ats_blocked`.

**If this adapter adds a new DB table** — register it in the **Data Controls Registry**
before marking the feature complete (see that section above). Pick a category, note FK
dependencies, and update the matching `_delete_*` helper in
`dashboard/api/routes/settings.py`.

---

### Common failure modes and fixes

| Symptom | Likely cause | Fix |
|---|---|---|
| `page.title() == "Blocked - <Board>"` immediately on goto | IP-level block | Change IP; wait; use semi-auto flow |
| `page.title() == "Just a moment..."` persists >20s | CF clearance expired or wrong IP | User must navigate to board in Chrome to refresh CF |
| `wait_for_selector` timeout on form inputs | React not rendered yet | Add `wait_for_selector('input[name^="q_"]', timeout=8000)` before scraping |
| Button click does nothing | SPA click not triggering React handler | Use JS click: `await btn.evaluate("b => b.click()")` |
| Next button advances but URL unchanged | SPA route change without URL change | Check DOM changes instead of URL; look for `aria-current="step"` progression |
| `FOREIGN KEY constraint failed` on `create_application` | `upsert_job` returned stale lastrowid | Always SELECT after upsert — never trust `cursor.lastrowid` for upserts |
| OTP filled into wrong field | `name*="code"` selector too broad | Use exact `name=` matches only |
| Answers show as blank on review page | React synthetic event not fired | Use `page.fill()` + `page.dispatch_event("input")` + `page.dispatch_event("change")` |
| Pop-up tab not captured by `expect_page` | Popup opened before listener registered | Fall back to polling `context.pages` |

---

## Adding a New Job Board Adapter

Follow this sequence for every new board.

### Phase 1 — Research (browser automation)

Before writing any code, explore the board's apply flow live using Claude's
browser tools (MCP chrome extension). The goal is to map every URL, DOM pattern,
and API call before designing anything.

**What to document during exploration:**
- Apply URL structure (direct link vs. redirect to a hosted ATS)
- Does it use an embedded iframe ATS?
- Step-by-step URL path for each form screen
- DOM structure of question pages (label selectors, input types, name attributes)
- Any CAPTCHA, 2FA, or bot-detection present
- Any GraphQL/REST API calls visible in DevTools Network tab
- Session/auth mechanism (cookie-based? OAuth? persistent?)
- Whether sessions survive Chrome restart (persistent user-data-dir)

**Output:** A written summary of every step, URL, and selector — saved in this
CLAUDE.md section as notes before any code is written.

### Phase 2 — Architecture decisions

For each board, answer:

| Question | Your board |
|---|---|
| Auth mechanism | |
| Apply approach (httpx / Playwright / hybrid) | |
| CAPTCHA type (if any) | |
| 2FA / OTP (if any) | |
| Discovery method (API / scrape / RSS) | |
| Session sharing needed? | |

### Phase 3 — Files to create/modify

**New files (minimal set for any board):**
```
envoy/ats/<board>.py                        ← ATSAdapter subclass
envoy/discovery/adapters/<board>.py         ← BaseDiscoveryAdapter subclass (if has feed)
```

**Files always modified:**
```
envoy/discovery/ats_classifier.py           ← add URL → ats_type detection
envoy/discovery/adapters/__init__.py        ← register new discovery adapter
envoy/orchestrator.py                       ← wire ATS adapter into self._adapters
config.yaml                                 ← add discovery.sources.<board>: false
envoy/config.py                             ← add DiscoverySourcesConfig field
```

**Files modified if new infrastructure needed:**
```
envoy/browser/manager.py                    ← already exists (shared)
envoy/captcha/solver.py                     ← already exists (shared)
envoy/candidate/profile.py                  ← add profile fields if new question types
envoy/ats/resolver.py                       ← add L1 mappings for new question patterns
```

### Phase 4 — CAPTCHA + session testing

Before wiring up the full adapter, test the CAPTCHA solver and session persistence
in isolation using the manual test script:

```bash
# 1. Start Chrome with persistent profile
google-chrome --remote-debugging-port=9222 \
  --user-data-dir=~/.envoy/chrome-profile &

# 2. Log into the board manually in that Chrome window

# 3. Run the e2e test script against a real job URL
python3 tools/test_<board>_e2e.py "<job_url>"
```

The test script should cover:
- CDP connection via `BrowserManager`
- CAPTCHA detection and solving via `CaptchaSolver` (if applicable)
- `get_form()` — scraping all question pages and printing the `FormSpec`

**Verify before shipping:**
- [ ] Chrome reconnects after restart without re-login
- [ ] CAPTCHA auto-passes on first checkbox click (most traffic)
- [ ] CAPTCHA image challenge solved correctly by gemma3:4b
- [ ] `get_form()` returns all screening questions with correct `field_type`
- [ ] OTP interception triggers and resolves within 60s (if 2FA present)

### Phase 5 — Full integration test

Once the adapter is implemented:
```bash
# Enable the board in config
# discovery.sources.<board>: true

# Run one discovery cycle and check jobs are stored
python3 -m envoy.discovery.run

# Run the orchestrator for one cycle (applies to top-scoring job)
python3 -m envoy.orchestrator
```

Check the dashboard Applications view to confirm the application was submitted
and `submitted_form_json` is populated.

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

**`resolve_form` returns a tuple:** `AnswerResolver.resolve_form()` returns
`(filled_answers: list[FilledAnswer], blocked: list[FormQuestion])`, NOT a
`FilledForm`. Build the `FilledForm` manually after resolving:
```python
filled_answers, blocked = resolver.resolve_form(spec, job_dict, app_id=app_id)
filled = FilledForm(form_spec=spec, answers=filled_answers,
                   resume_path=profile.resume_path or "", cover_letter=None)
```

### playwright-stealth

Installed (`pip install playwright-stealth`) and wired into `BrowserManager.get_page()`
via `_apply_stealth()`. Patches `navigator.webdriver`, timing APIs, and other JS
fingerprint signals. Apply it to every page, not just new ones:

```python
from playwright_stealth import stealth_async
await stealth_async(page)
```

**Limitation:** stealth only fixes JavaScript-level detection. It does NOT fix
HTTP-level blocks. If the IP or session is hard-blocked, stealth is irrelevant.

---

## Reading the Gmail Inbox

`GmailClient` in `envoy/email/gmail_client.py` wraps the Gmail v1 REST API.
Requires `gmail_client_id`, `gmail_client_secret`, `gmail_refresh_token` in
`CredentialsStore` (not yet configured — Phase 5a setup pending).

**Available methods:**
- `search_messages(query, max_results)` — Gmail search syntax, returns full message dicts
- `list_message_ids_since(history_id)` — history-based polling (used by monitor)
- `get_message(message_id)` — fetch single message by ID

---

## Common Tasks

### Run the mock board (required before discovery during development)
```bash
uvicorn tools.mock_board.main:app --port 8889 --reload
```

### Run discovery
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

### Re-discover Levels.fyi endpoint (if broken)
1. Open `https://www.levels.fyi/company/stripe/` with DevTools → Network → Fetch/XHR
2. Find request returning salary JSON (look for `p50`, `median`, `percentiles`)
3. Update `_PRIMARY_API_URL` in `envoy/enrichment/providers/levels.py`

### Re-extract Layoffs.fyi Airtable key (if 401/403)
1. Open `https://layoffs.fyi` with DevTools → Network, filter by `airtable.com`
2. Copy `Authorization: Bearer <KEY>` from any request
3. `CredentialsStore().set("airtable_layoffs_api_key", "<key>")`

