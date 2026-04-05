# Job Agent — Claude Instructions

## Project Overview

Autonomous job application agent. Discovers listings, enriches company data,
scores opportunities, applies, monitors a dedicated inbox, and notifies the
candidate of emails needing a response. Framework-agnostic — no Claude/MCP
dependency in core infrastructure.

## Current Phase Status

| Phase | Description                          | Status      | Priority |
|-------|--------------------------------------|-------------|----------|
| 1     | Scaffolding                          | Complete    | —        |
| 2.1   | Discovery Infrastructure             | Complete    | —        |
| 2.2a  | Company Enrichment Providers         | Complete    | —        |
| 2.2a.1| Glassdoor SA enrichment scraper      | Pending     | Normal   |
| 2.2b  | Company Scoring Engine               | Complete    | —        |
| 2.2b.1| Ghosting Signal + Disqualifier       | Pending     | Normal   |
| 2.2b.2| Contract Role Scoring                | Pending     | Normal   |
| 2.2c  | Company Enrichment History           | Pending     | Normal   |
| 2.3   | Discovery Adapters (JobSpy)          | Complete    | —        |
| 2.3f  | Contract Role Classification at Discovery | Pending | Normal  |
| 2.3a  | Automated Job Board Research         | Pending     | Low      |
| 2.3e  | Remaining job board adapters         | Pending     | Normal   |
| 2.3b  | Multithreaded Discovery + SQLite WAL | Pending     | Low      |
| 2.3c  | IP Rotation — harden & validate      | Pending     | Low      |
| 2.3d  | Glassdoor SA support in JobSpy       | Pending     | Low      |
| 3     | ATS Adapter Layer                    | Complete    | —        |
| 3c    | Interview Prep Kit (LLM)             | Pending     | Normal   |
| 3a    | ATS Dashboard (Vue 3 + FastAPI)      | Complete    | —        |
| 3b    | Dashboard Settings (weights, prefs)  | Complete    | —        |
| 4     | Application Flow (core)              | Complete    | —        |
| 4a    | Candidate Profile & Portfolio        | Complete    | —        |
| 4a.1  | LLM Context Audit + Server Provision | Pending     | Normal   |
| 4b    | Real-time Company Signals            | Pending     | Normal   |
| 4c    | LLM Application Builder              | Complete    | —        |
| 4d    | LLM Infrastructure (Ollama + Qwen)   | Pending     | Normal   |
| 4e    | Application Submission Audit Log     | Complete    | —        |
| 4f    | Phone Number Format Normalisation    | Pending     | Normal   |
| 5a    | Email Monitor — Gmail Infrastructure | Complete    | —        |
| 5b    | Email Monitor — Classification + Linking | Complete | —        |
| 5c    | Email Monitor — Dashboard Integration | Complete   | —        |
| 6     | Orchestration                        | Complete    | —        |
| 6a    | Dashboard — cyberpunk dark theme     | Pending     | Low      |
| 7a    | Monitoring — Funnel Metrics + Time Axis | Pending  | Normal   |
| 7b    | Monitoring — Segmented Metrics       | Pending     | Normal   |
| 7c    | Monitoring — Answer Quality Analysis | Pending     | Normal   |
| 7d    | Monitoring — Ghosting Analytics      | Pending     | Normal   |
| 7e    | Monitoring — Interview + Offer Conversion | Pending | Normal   |
| 7e.1  | Interview Priority Scoring           | Pending     | Low      |
| 7f    | Monitoring — Profile Gap Analysis    | Pending     | Normal   |
| 7f.1  | Gap — Salary Floor vs. Market        | Pending     | Low      |
| 7f.2  | Gap — Title Mismatch                 | Pending     | Low      |
| 7f.3  | Gap — Location/Remote Mismatch       | Pending     | Low      |
| 7f.4  | Market — ATS Distribution            | Pending     | Low      |
| 7f.5  | Market — Posting Velocity by Company | Pending     | Low      |
| 7f.6  | Market — Score Distribution of Discovered Jobs | Pending | Low  |
| 7f.7  | Scoring — Disqualifier Hit Rate      | Pending     | Low      |
| 7f.8  | Scoring — Score Band vs. Application Rate | Pending | Low      |
| 8     | Proactive Outreach                   | Pending     | Normal   |
| 11a   | Inbound Outreach — Detection + Classification | Pending | Normal |
| 11b   | Inbound Outreach — Draft Reply Generation | Pending | Normal  |
| 11c   | Inbound Outreach — Agency Entity + Enrichment | Pending | Normal |
| 11d   | Inbound Outreach — Agency Intelligence | Pending   | Low      |
| 11e   | Inbound Outreach — Candidate Portal  | Pending     | Low      |
| 9     | Self-Improvement (LLM Feedback Loop) | Pending     | Low      |
| 10a   | Application Timing Optimisation      | Pending     | Low      |
| 10b   | Cover Letter Generation              | Pending     | Low      |
| 10c   | Referral Detection                   | Pending     | Low      |
| 10d   | Rejection Pattern Analysis           | Pending     | Low      |
| 10e   | Company Blacklist / Whitelist        | Pending     | Low      |
| 10f   | Application Pacing + Rate Limiting   | Pending     | Medium   |
| 10g   | Cross-Source Duplicate Role Detection | Pending    | Low      |
| 10h   | Offer Comparison Dashboard           | Pending     | Low      |
| 10i   | Stale Listing Detection              | Pending     | Low      |
| 10j   | Follow-up Automation (ack thread)    | Pending     | Low      |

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
credentials store        ← encrypted secrets (~/.job-agent/credentials.enc)
SQLite database          ← jobs, applications, status_history, companies, learned_answers, …
────────────────────────────────────────────────────────────────────
job_agent/
  discovery/
    base.py              ← BaseDiscoveryAdapter, @register, get_enabled_adapters
    orchestrator.py      ← DiscoveryOrchestrator
    handler.py           ← DiscoveryHandler — filter, dedup, resolve, store, score
    ats_classifier.py    ← classify apply URL → ats_type + extract board token
    schemas.py           ← Job, Company Pydantic models
    dedup.py             ← compute_dedup_hash, is_duplicate
    company.py           ← resolve_company
    run.py               ← run_discovery(config, db) — CLI entry point
    adapters/
      jobspy.py          ← JobSpy (Indeed SA) — disabled by default during dev
      mock_board.py      ← MockBoardAdapter — local test board (enabled by default)
      remoteok.py        ← stub — Phase 2.3e
      remotive.py        ← stub — Phase 2.3e
      hn_who_is_hiring.py← stub — Phase 2.3e
      greenhouse.py      ← stub — Phase 2.3e
      lever.py           ← stub — Phase 2.3e
  enrichment/
    base.py              ← BaseEnrichmentProvider, EnrichmentResult
    runner.py            ← EnrichmentRunner
    providers/
      layoffs.py         ← Layoffs.fyi via Airtable API
      glassdoor.py       ← HTTP scraper (httpx + BeautifulSoup, Playwright fallback)
      levels.py          ← Levels.fyi internal API
  scoring/
    scorer.py            ← JobScorer — deterministic signals + disqualifiers
    schemas.py           ← SignalResult, ScoringResult
    run.py               ← rescore_all(config, db) — CLI entry point
  ats/
    base.py              ← ATSAdapter (abstract: detect, get_form, submit)
    schemas.py           ← FormSpec, FormQuestion, FilledForm, FilledAnswer, ApplicationResult
    resolver.py          ← AnswerResolver — 4-level priority chain
    mock_board.py        ← MockBoardATSAdapter (localhost:8889)
    greenhouse.py        ← GreenhouseAdapter — Phase 3
    lever.py             ← LeverAdapter — Phase 3
  application/
    runner.py            ← ApplicationRunner — pending → submitted state machine
  candidate/
    profile.py           ← CandidateProfile model, load_profile(), save_profile()
  llm/
    client.py            ← LLMClient — Ollama /api/generate wrapper
    answer.py            ← generate_answer(), normalize_answer(), is_same_question()
  email/
    monitor.py           ← stub — Phase 5
  credentials/
    store.py             ← CredentialsStore (get/set/delete, encrypted)
  database/
    tracker.py           ← DatabaseTracker (SQLite wrapper)
    migration.py         ← apply_migration(), apply_phase4_migration(), apply_settings_migration()
  config.py              ← AppConfig, load_config()
  logging_setup.py       ← structured JSON logging
  orchestrator.py        ← top-level orchestrator stub — Phase 6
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

**Key dependencies:** `job_agent/enrichment/providers/glassdoor.py` only —
no schema or runner changes required.

**Caveat:** SA `.co.za` pages may have stricter bot detection than `.com`.
Test both httpx and Playwright paths before shipping.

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
```
pending → form_fetched → ready_to_submit → submitted
                │
                └─► needs_input  ←── user resolves ──► ready_to_submit
```
Applications in `needs_input` are held. Nothing is submitted until all required questions resolved.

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
`extract_structure()` in `job_agent/resume/extractor.py` prompts the LLM to split
experience dates: `start` = start month/year only, `end` = end month/year only (or
`null` for explicitly ongoing roles). The Jinja2 template renders
`start – end` when `end` is present, or `start – Present` when `end` is `null`.
If re-extraction is needed (e.g. after changing the model), trigger it via
`PUT /api/profile` with `extract_resume: true`.

### Settings persistence (Phase 3b)
`config.yaml` is loaded as defaults on first run and seeded into a `settings` table
in SQLite. After that the DB is the live source of truth — `config.yaml` is not
written back to. The FastAPI settings endpoints read/write the `settings` table only.

Settings exposed in the dashboard UI:

| Setting | UI control |
|---|---|
| Score weights (stability, culture, salary, recency, remote, funding) | Sliders |
| Company/job score blend | Slider |
| `min_match_score` application threshold | Slider |
| `max_applications_per_day` | Number input |
| `salary_floor` + currency | Number input |
| `remote_ok` | Toggle |
| `candidate.roles` / `locations` | Tag inputs |

### IP rotation
Mullvad VPN rotation script available for rate-limited sources. Interface:
`IPRotator(command, wait_seconds).rotate()` — standalone utility, not coupled
to any specific adapter.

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
against `candidate.roles` in settings. Surface titles that appear frequently
in relevant listings but aren't in your search terms — e.g. you search
"Backend Engineer" but "Platform Engineer" and "Infrastructure Engineer" appear
in 40% of matching listings. Actionable: add missing titles to `candidate.roles`.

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
Greenhouse/Lever board, Indeed, and LinkedIn. Existing dedup operates within a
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

### Contract role classification at discovery (Phase 2.3f)
Job listings don't reliably label themselves as contract vs. permanent.
Classification happens in two passes:

1. **Adapter level** — use source-native filters where available (JobSpy
   `job_type=contract`, RemoteOK contract tag). Not all sources expose this.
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

### Interview prep kit (Phase 3c)
When an application transitions to `interview_scheduled`, the agent generates
a prep kit via LLM and stores it on the application record.

Inputs to the LLM call:
- Job description
- Company enrichment data (Glassdoor, Levels, layoff history)
- Candidate profile + portfolio
- Application answers submitted (from `submitted_form_json`)

Output (structured JSON stored in `applications.prep_kit_json`):
- Likely interview questions (technical + behavioural)
- Suggested talking points per question
- Company-specific context (recent news, culture signals, known interview style)
- Questions the candidate should ask the interviewer

Surfaced in the dashboard Applications view as a "Prep Kit" panel when the
application status is `interview_scheduled` or later.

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

**Discord notifier** (`job_agent/email/notifier.py` — `DiscordNotifier`):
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

## LLM Infrastructure (Undecided — pending context audit)

Speed is not a priority. The agent runs in batches. Key requirements are:
- Large context window (company profile + job description + candidate profile + portfolio)
- Strong categorization / structured output (rejection classification, scoring)

### Candidate servers (Hetzner)

| Server | RAM | Price/mo | Max model | Context |
|--------|-----|----------|-----------|---------|
| AX52   | 64GB | €49 | Qwen 2.5 32B Q4_K_M (~22GB) | 32K |
| AX102  | 128GB | €89 | Qwen 2.5 72B Q4_K_M (~40GB) | 128K |

LLM server: **Ollama** (REST API on :11434, easy model swaps)
Model family: **Qwen 2.5** (best-in-class for structured output and categorization)

### Blocker before committing

**Must calculate actual average context size before choosing a server.**
Estimated context per application call:

| Component | Estimated tokens |
|-----------|-----------------|
| System prompt | ~1K |
| Candidate profile + resume | ~2K |
| Portfolio summaries | ~3K |
| Company enrichment data | ~2K |
| Job description (full) | ~2K |
| Screening questions | ~1K |
| **Total estimate** | **~11K** |

These are rough estimates. Before committing to AX52 (32K context limit):
1. Build out Phase 4a (candidate profile + portfolio) and measure actual token counts
2. Run 20–30 real job descriptions through a tokenizer and measure
3. If p95 context size stays under 25K → AX52 is safe
4. If p95 context size exceeds 25K → AX102 required

The upgrade path is straightforward — Ollama + same model, just a larger server.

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

## Testing Conventions

```bash
# Unit tests only (fast, no network)
pytest tests/ -m "not integration"

# Integration tests (live network, some need credentials)
pytest tests/ -m integration

# Full with coverage
pytest tests/ -v --cov=job_agent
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

---

## Config Structure (config.yaml)

```yaml
candidate:
  roles: []
  locations: []
  remote_ok: true
  salary_floor: 0

limits:
  max_applications_per_day: 20
  min_match_score: 0.6

discovery:
  sources:
    mock_board: true     # safe local testing — disable when using real boards
    jobspy: false        # disabled during development — real job boards
    remoteok: false      # stub — Phase 2.3e
    remotive: false      # stub — Phase 2.3e
    hn_who_is_hiring: false  # stub — Phase 2.3e
    greenhouse: false    # stub — Phase 2.3e
    lever: false         # stub — Phase 2.3e
  mock_board:
    base_url: "http://localhost:8889"
    board_token: "mock"
  jobspy:
    search_terms: ["software engineer"]
    location: "South Africa"
    results_wanted: 50
    hours_old: 72
  ip_rotation:
    enabled: false
    command: ""
    wait_seconds: 10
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

## Working Pattern — Implementation Prompts

Non-trivial implementation tasks (new phases, significant features) are handed off
via detailed prompt files written to `~/Downloads/`. This window handles design and
conceptualisation; separate windows pick up the prompt files and execute them.

Prompt files follow the naming convention `<phase_id>_<description>_prompt.md`:

| File | Phase |
|------|-------|
| `~/Downloads/phase6_orchestrator_prompt.md` | Phase 6 — Orchestrator |
| `~/Downloads/phase5a_email_monitor_prompt.md` | Phase 5a — Gmail Infrastructure |

When a user says "let's do X next", discuss the design here then write the prompt
to `~/Downloads/`. Do not start editing project files directly.

---

## Common Tasks

### Run the mock board (required before discovery during development)
```bash
uvicorn tools.mock_board.main:app --port 8889 --reload
```

### Run discovery
```bash
python -m job_agent.discovery.run
```

### Run the dashboard
```bash
# Backend (terminal 1)
uvicorn dashboard.api.main:app --reload --port 8000

# Frontend (terminal 2)
cd dashboard/frontend && npm run dev
# Opens at http://localhost:5173
```

### Run enrichment on a single company
```python
from job_agent.enrichment import EnrichmentRunner
from job_agent.config import load_config
from job_agent.discovery.schemas import Company

runner = EnrichmentRunner(load_config())
results = runner.enrich(Company(name="Stripe", domain="stripe.com", id=1))
```

### Add a credential
```python
from job_agent.credentials.store import CredentialsStore
CredentialsStore().set("airtable_layoffs_api_key", "<key>")
```

### Re-discover Levels.fyi endpoint (if broken)
1. Open `https://www.levels.fyi/company/stripe/` with DevTools → Network → Fetch/XHR
2. Find request returning salary JSON (look for `p50`, `median`, `percentiles`)
3. Update `_PRIMARY_API_URL` in `job_agent/enrichment/providers/levels.py`

### Re-extract Layoffs.fyi Airtable key (if 401/403)
1. Open `https://layoffs.fyi` with DevTools → Network, filter by `airtable.com`
2. Copy `Authorization: Bearer <KEY>` from any request
3. `CredentialsStore().set("airtable_layoffs_api_key", "<key>")`

### Validate IP rotation end-to-end (future subtask)
`IPRotator` does a blind `time.sleep(wait_seconds)` after running the rotation
command — it does not verify the new IP is actually reachable before returning.
If the VPN takes longer than `wait_seconds` to reconnect, the next scrape
request will fail. To harden:
1. Poll for connectivity after the command (e.g. `mullvad status` or ping a
   known host) with a timeout instead of sleeping blindly
2. Run a live end-to-end test: enable rotation with a real Mullvad command,
   run two JobSpy search terms, confirm the outgoing IP changed between them

### Add Glassdoor support to JobSpy for South Africa (future subtask)
JobSpy's `model.py` has a hard-coded country enum — `SOUTHAFRICA` is missing
from the Glassdoor domain mapping, so it raises before making any network
request. Glassdoor does operate in SA (`glassdoor.co.za`). To fix:
1. Fork python-jobspy or patch `jobspy/model.py` — add `SOUTHAFRICA` to the
   `glassdoor_domain_value` property mapping it to `"www.glassdoor.co.za"`
2. Re-add `"glassdoor"` to `site_name` in `job_agent/discovery/adapters/jobspy.py`
3. Open a PR upstream to python-jobspy
