# Job Agent

An autonomous agent that discovers job listings across multiple job boards, applies to them, monitors a dedicated email inbox for responses, classifies inbound emails (rejection vs. non-rejection), and forwards non-rejections to your personal email.

The agent is framework-agnostic and runs standalone — no MCP infrastructure required. MCP servers are optional adapters used during job discovery.

---

## Architecture Summary

```
config.yaml          ← non-secret runtime settings (roles, limits, polling)
credentials store    ← encrypted secrets (API keys, OAuth tokens)
database             ← SQLite tracker (jobs, applications, status history, companies)
─────────────────────────────────────────────────────────────────────────────────────
discovery/           ← job discovery pipeline
  adapters/          ← board adapters (RemoteOK, Remotive, HN, Greenhouse, Lever, JobSpy)
  enrichment/        ← company enrichment providers (Layoffs.fyi, Glassdoor, Levels.fyi)
ats/                 ← ATS adapters (application submission)
email/               ← inbox monitor, rejection classifier, forwarder
orchestrator         ← autonomous loop tying all phases together
```

Flow (once all phases complete):
1. Board adapters discover listings → companies enriched with Glassdoor/salary/layoff data
2. Companies + listings scored against candidate preferences
3. Qualifying listings → dispatched to appropriate ATS adapter
4. Results logged to SQLite tracker
5. Email monitor polls dedicated inbox → classifies → forwards non-rejections

---

## Phase Status

| Phase | Description                        | Status      |
|-------|------------------------------------|-------------|
| 1     | Scaffolding                        | Complete    |
| 2.1   | Discovery Infrastructure           | Complete    |
| 2.2a  | Company Enrichment Providers       | Complete    |
| 2.2b  | Company Scoring Engine             | Pending     |
| 2.3   | Discovery Adapters (boards)        | Pending     |
| 3     | ATS Adapter Layer                  | Pending     |
| 4     | Application Flow                   | Pending     |
| 5     | Email Monitor                      | Pending     |
| 6     | Orchestration                      | Pending     |
| 7     | Proactive Outreach                 | Pending     |

---

## Company Enrichment (Phase 2.2a)

When a new company is seen during discovery, three providers run automatically and populate the company record in SQLite.

| Provider     | Data                                                        | Credentials required |
|--------------|-------------------------------------------------------------|----------------------|
| Layoffs.fyi  | `layoff_flag`, `layoff_date`, `layoff_size`                 | Airtable API key (free, extract from devtools) |
| Glassdoor    | `glassdoor_rating`, `glassdoor_ceo_approval`, `glassdoor_review_count`, interview signals | None |
| Levels.fyi   | `eng_salary_p25/p50/p75`, `equity_typical`, `bonus_typical` | None |

Enriched data is cached in SQLite and refreshed after `company_cache_ttl_days` (default: 7 days).

### Layoffs.fyi setup

The provider queries the public Airtable base behind layoffs.fyi. You need to extract the API key once via browser devtools:

1. Open [layoffs.fyi](https://layoffs.fyi) with DevTools → Network tab open
2. Filter requests by `airtable.com`
3. Copy the `Authorization: Bearer <KEY>` value from any Airtable request
4. Store it:

```python
from job_agent.credentials.store import CredentialsStore
store = CredentialsStore()
store.set("airtable_layoffs_api_key", "<key>")
```

If the provider returns 401/403, the key has rotated — re-extract it.

### Levels.fyi endpoint

Levels.fyi has no public API. The provider hits an internal endpoint observed via devtools. If it stops returning data, re-discover the endpoint:

1. Open `https://www.levels.fyi/company/stripe/` in Chrome with DevTools → Network → Fetch/XHR
2. Find the request returning salary JSON (look for `p50`, `median`, `percentiles`)
3. Update `_PRIMARY_API_URL` in `job_agent/enrichment/providers/levels.py`

### Enrichment config

```yaml
# config.yaml
enrichment:
  providers:
    layoffs_fyi: true
    levels_fyi: true
    glassdoor: true
    crunchbase: false   # Phase 2.2b
    blind: false        # Phase 2.2b
  glassdoor:
    use_playwright: false   # set true if plain HTTP stops working
    timeout_seconds: 15
    max_retries: 3
```

### Running enrichment manually

```python
from job_agent.enrichment import EnrichmentRunner
from job_agent.config import load_config
from job_agent.discovery.schemas import Company

config = load_config()
company = Company(name="Stripe", domain="stripe.com", id=1)
runner = EnrichmentRunner(config)
results = runner.enrich(company)
print(company.glassdoor_rating, company.eng_salary_p50, company.layoff_flag)
```

---

## Job Board Research

### Discovery + Apply (via API)

| Board           | URL                    | API                                                                   | MCP Support                              |
|-----------------|------------------------|-----------------------------------------------------------------------|------------------------------------------|
| Greenhouse      | boards.greenhouse.io   | Job Board API (public, no auth) + Candidates API (apply)              | No official MCP — third-party via Gumloop, Zapier, Apify |
| Lever           | hire.lever.co          | Jobs API (public) + application submission endpoint                   | No official MCP — Apify scraper only |
| SmartRecruiters | smartrecruiters.com    | Full public REST API + OpenAPI spec (API key required)                | No official MCP — Workato, Apify |
| BambooHR        | bamboohr.com           | REST API for customers (API key required)                             | No official MCP — GitHub, Zapier |

### Discovery Only (MCP available)

| Board   | URL                                  | Notes                                                              |
|---------|--------------------------------------|--------------------------------------------------------------------|
| Indeed  | indeed.com                           | Official MCP (beta, Claude-only); Partner API only (no public search) |
| Dice    | dice.com                             | Official MCP (Jan 2026, no account needed, 13+ filters); no public API |
| JobSpy  | github.com/borgius/jobspy-mcp-server | Multi-platform MCP covering LinkedIn, Indeed, Glassdoor, ZipRecruiter, Google Jobs via scraping |

### Discovery Only (public API, no MCP)

| Board           | URL                          | Notes                                                |
|-----------------|------------------------------|------------------------------------------------------|
| RemoteOK        | remoteok.com/api             | Free public JSON API, no key required                |
| Remotive        | remotive.com/api/remote-jobs | Free public API, no key required, max 4 req/day      |
| HN Who's Hiring | hn.algolia.com/api/v1        | Free, no key, monthly thread via Algolia             |

### Defunct

| Board               | Notes                        |
|---------------------|------------------------------|
| Stack Overflow Jobs | Shut down March 2022         |
| GitHub Jobs         | Shut down August 2021        |

### ATS Adapter Routing

Apply URLs are classified at apply-time to select the right adapter:

| URL Pattern            | Adapter                 |
|------------------------|-------------------------|
| boards.greenhouse.io/* | Greenhouse adapter      |
| jobs.lever.co/*        | Lever adapter           |
| *.workday.com/*        | Browser automation      |
| mailto:*               | Email adapter (Phase 5) |
| anything else          | Browser automation fallback |

---

## Setup

### Prerequisites

- Python 3.11+
- pip

### Install

```bash
pip install -e ".[dev]"
```

### Credentials Store

Secrets are stored in an encrypted file at `~/.job-agent/credentials.enc`.

**Set your master password** (required before using the agent):
```bash
export JOB_AGENT_MASTER_PASSWORD="your-strong-password"
```

Add it to your shell profile to persist across sessions. The salt and encrypted store are created automatically on first use.

**Managing credentials:**
```python
from job_agent.credentials.store import CredentialsStore

store = CredentialsStore()
store.set("greenhouse_api_key", "sk-...")
store.set("airtable_layoffs_api_key", "key...")
store.get("greenhouse_api_key")   # → "sk-..."
store.delete("greenhouse_api_key")
```

Convention: `<service>_<credential_type>` (e.g. `lever_api_key`, `airtable_layoffs_api_key`).

### Configuration

Edit `config.yaml`:

```yaml
candidate:
  roles: ["Software Engineer", "Backend Engineer"]
  locations: ["Remote", "New York, NY"]
  remote_ok: true
  salary_floor: 120000

limits:
  max_applications_per_day: 20
  min_match_score: 0.6
```

### Log Level

```bash
export JOB_AGENT_LOG_LEVEL=DEBUG   # DEBUG | INFO | WARNING | ERROR
```

Logs are written to stdout (JSON) and `~/.job-agent/logs/agent.log` (rotating, 10 MB × 5).

### Run

```bash
job-agent
# or
python -m job_agent.orchestrator
```

### Run Tests

```bash
# Unit tests only (no network, no credentials)
pytest tests/ -m "not integration"

# Integration tests (live network, some require credentials)
pytest tests/ -m integration

# All tests with coverage
pytest tests/ -v --cov=job_agent
```

---

## Contributing / Adding a New Adapter

### New Job Board Adapter (Phase 2.3)

1. Create `job_agent/discovery/adapters/<name>.py`
2. Subclass `BaseDiscoveryAdapter` and apply `@register`:
   ```python
   from job_agent.discovery.base import BaseDiscoveryAdapter, register

   @register
   class MyBoardAdapter(BaseDiscoveryAdapter):
       name = "myboard"

       def requires_credentials(self) -> bool:
           return False

       def fetch(self) -> list[Job]:
           # fetch and return list of Job objects
           ...
   ```
3. Enable it in `config.yaml` under `discovery.sources.myboard: true`.
4. Add any required credentials via `CredentialsStore` and document the key name.
5. Add tests in `tests/test_adapter_<name>.py`.

### New Enrichment Provider

1. Create `job_agent/enrichment/providers/<name>.py`
2. Subclass `BaseEnrichmentProvider` (or `HttpScraperProvider` / `AirtableProvider`):
   ```python
   from job_agent.enrichment.base import BaseEnrichmentProvider, EnrichmentResult
   from job_agent.discovery.schemas import Company

   class MyProvider(BaseEnrichmentProvider):
       name = "my_provider"       # must match EnrichmentProvidersConfig field
       fields = ["some_field"]    # Company fields this provider populates

       def requires_credentials(self) -> bool:
           return False

       def enrich(self, company: Company) -> EnrichmentResult:
           # populate company fields, return EnrichmentResult
           ...
   ```
3. Add `my_provider: bool = False` to `EnrichmentProvidersConfig` in `config.py`.
4. Add the instantiation block to `EnrichmentRunner._build_providers()` in `runner.py`.
5. Add tests in `tests/enrichment/test_<name>.py` — unit tests with mocked HTTP and at least one `@pytest.mark.integration` live test.

### New ATS Adapter (Phase 3)

1. Create `job_agent/ats/<name>.py`
2. Subclass `ATSAdapter` from `job_agent.ats.base`:
   ```python
   from job_agent.ats.base import ATSAdapter

   class MyATSAdapter(ATSAdapter):
       def detect(self, apply_url):
           return "myats.com" in apply_url

       def apply(self, job, resume_path, cover_letter):
           return {"success": True, "adapter": "myats", "external_id": None, "notes": None}
   ```
3. Register in the adapter registry (Phase 3).
4. Add tests in `tests/ats/test_<name>.py`.

---

## Phase 7 — Proactive Outreach

Rather than relying solely on posted job listings, Phase 7 extends the agent to identify companies that need help before they've posted anything — and reach out directly.

### Signal Sources

**Technical signals** — the company has a visible problem:
- Broken, outdated, or missing website (scrape business directories)
- Poor Lighthouse/performance scores on existing site
- Stale GitHub repos with open "help wanted" issues
- No technical presence at all (listed in business directory but no website)
- Job posts for non-tech roles at companies with no engineers

**Intent signals** — the company is about to need someone:
- ProductHunt / BetaList launch with no tech co-founder visible
- Funding announcement (just raised = about to build)
- Founder posting technical questions on Reddit / HN / Twitter/X
- Newly incorporated companies (Companies House / state registry)
- HN Who's Hiring posts from founders with no engineering team yet

### Outreach Flow

```
signal detected
      ↓
qualify: do they need what the candidate offers?
      ↓
find contact: Hunter.io, website scrape
      ↓
draft personalised cold email (agent email)
      ↓
send → tracked in applications table (type: outreach)
      ↓
monitor reply → same email pipeline as job applications
```

### Schema

No new tables required. The existing schema handles outreach via:
- `applications.source` = `"outreach_cold"`
- `applications.type` = `"outreach"`
- Company record used as prospect record (contact details, signal notes)

### Scoring Differences

Outreach targets are scored differently from job listings:
- Signal strength (how strong is the indicator of need?)
- Contact quality (founder direct vs. generic info@ email)
- Company stage (early = more likely to need freelance/contract help)
- No job match score — fit is inferred from company context
