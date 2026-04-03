# Job Agent

An autonomous agent that discovers job listings across multiple job boards, applies to them, monitors a dedicated email inbox for responses, classifies inbound emails (rejection vs. non-rejection), and forwards non-rejections to your personal email.

The agent is framework-agnostic and runs standalone — no MCP infrastructure required. MCP servers are optional adapters used during job discovery.

---

## Architecture Summary

```
config.yaml          ← non-secret runtime settings (roles, limits, polling)
credentials store    ← encrypted secrets (API keys, OAuth tokens)
database             ← SQLite tracker (jobs, applications, status history)
─────────────────────────────────────────────────────────────────────────
boards/              ← job board adapters (discovery)
ats/                 ← ATS adapters (application submission)
email/               ← inbox monitor, rejection classifier, forwarder
orchestrator         ← autonomous loop tying all phases together
```

Flow (once all phases complete):
1. Board adapters discover listings → scored against candidate preferences
2. Qualifying listings → dispatched to appropriate ATS adapter
3. Results logged to SQLite tracker
4. Email monitor polls dedicated inbox → classifies → forwards non-rejections

---

## Phase Status

| Phase | Description          | Status   |
|-------|----------------------|----------|
| 1     | Scaffolding          | Complete |
| 2.1   | Discovery Infrastructure | Pending |
| 2.2   | Scoring & Ranking    | Pending  |
| 2.3   | Discovery Adapters (MCP + API) | Pending |
| 3     | ATS Adapter Layer    | Pending  |
| 4     | Application Flow     | Pending  |
| 5     | Email Monitor        | Pending  |
| 6     | Orchestration        | Pending  |
| 7     | Proactive Outreach   | Pending  |

---

## Job Board Research

### Discovery + Apply (via API)

| Board          | URL                    | API                                          | MCP Support                              |
|----------------|------------------------|----------------------------------------------|------------------------------------------|
| Greenhouse     | boards.greenhouse.io   | Job Board API (public, no auth) + Candidates API (apply) | No official MCP — third-party via Gumloop, Zapier, Apify |
| Lever          | hire.lever.co          | Jobs API (public) + application submission endpoint | No official MCP — Apify scraper only |
| SmartRecruiters| smartrecruiters.com    | Full public REST API + OpenAPI spec (API key required) | No official MCP — Workato, Apify |
| BambooHR       | bamboohr.com           | REST API for customers (API key required)    | No official MCP — GitHub, Zapier        |

### Discovery Only (MCP available)

| Board   | URL                               | Notes                                                     |
|---------|-----------------------------------|-----------------------------------------------------------|
| Indeed  | indeed.com                        | Official MCP (beta, Claude-only); Partner API only (no public search) |
| Dice    | dice.com                          | Official MCP (Jan 2026, no account needed, 13+ filters); no public API |
| JobSpy  | github.com/borgius/jobspy-mcp-server | Multi-platform MCP covering LinkedIn, Indeed, Glassdoor, ZipRecruiter, Google Jobs via scraping |

### Discovery Only (public API, no MCP)

| Board         | URL                    | Notes                                          |
|---------------|------------------------|------------------------------------------------|
| RemoteOK      | remoteok.com/api       | Free public JSON API, no key required          |
| Remotive       | remotive.com/api/remote-jobs | Free public API, no key required, max 4 req/day |
| HN Who's Hiring | hn.algolia.com/api/v1 | Free, no key, monthly thread via Algolia      |

### Defunct

| Board              | Notes                          |
|--------------------|--------------------------------|
| Stack Overflow Jobs | Shut down March 2022          |
| GitHub Jobs        | Shut down August 2021          |

### ATS Adapter Routing

Apply URLs are classified at apply-time to select the right adapter:

| URL Pattern            | Adapter               |
|------------------------|-----------------------|
| boards.greenhouse.io/* | Greenhouse adapter    |
| jobs.lever.co/*        | Lever adapter         |
| *.workday.com/*        | Browser automation    |
| mailto:*               | Email adapter (Phase 5) |
| anything else          | Browser automation fallback |

---

## Setup

### Prerequisites

- Python 3.11+
- [uv](https://github.com/astral-sh/uv) or pip

### Install

```bash
# From the project root
pip install -e ".[dev]"
```

### Credentials Store

Secrets are stored in an encrypted file at `~/.job-agent/credentials.enc`.

**Set your master password** (required before using the agent):
```bash
export JOB_AGENT_MASTER_PASSWORD="your-strong-password"
```

Add it to your shell profile to persist across sessions. The salt and encrypted
store are created automatically on first use.

**Managing credentials:**
```python
from job_agent.credentials.store import CredentialsStore

store = CredentialsStore()
store.set("greenhouse_api_key", "sk-...")
store.set("gmail_oauth_token", "ya29....")
store.get("greenhouse_api_key")   # → "sk-..."
store.delete("greenhouse_api_key")
```

Use a consistent naming convention: `<service>_<credential_type>`
(e.g., `lever_api_key`, `gmail_client_secret`, `smartrecruiters_api_key`).

### Configuration

Edit `config.yaml` to set your preferences:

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
pytest tests/
pytest tests/ -v --cov=job_agent
```

---

## Contributing / Adding a New Adapter

### New Job Board Adapter (Phase 2)

1. Create `job_agent/boards/<name>.py`
2. Subclass `JobBoard` from `job_agent.boards.base`:
   ```python
   from job_agent.boards.base import JobBoard

   class MyBoardAdapter(JobBoard):
       source_name = "myboard"

       def fetch_listings(self, roles, locations, *, remote_ok=True):
           # fetch and return list of listing dicts
           ...

       def get_apply_url(self, listing):
           return listing.get("apply_url") or listing["url"]
   ```
3. Each listing dict must contain `external_id`, `title`, `company`, `url` at minimum.
4. Re-export from `job_agent/boards/__init__.py`.
5. Add any required credentials via `CredentialsStore` and document the key name.
6. Add tests in `tests/boards/test_<name>.py`.
7. Add a row to the job board table in this README.

---

## Phase 7 — Proactive Outreach

Rather than relying solely on posted job listings, Phase 7 extends the agent to
identify companies that need help before they've posted anything — and reach out
directly.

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
- LinkedIn showing rapid headcount growth in non-tech departments
- Newly incorporated companies (Companies House / state registry)
- HN Who's Hiring posts from founders with no engineering team yet

### Outreach Flow

```
signal detected
      ↓
qualify: do they need what the candidate offers?
      ↓
find contact: LinkedIn, Hunter.io, website scrape
      ↓
draft personalised cold email (agent email)
      ↓
send → tracked in applications table (type: outreach)
      ↓
monitor reply → same email pipeline as job applications
```

### Schema

No new tables required. The existing schema handles outreach via:
- `applications.source` = "outreach_cold"
- `applications.type` = "outreach"
- Company record used as prospect record (contact details, signal notes)

### Scoring Differences

Outreach targets are scored differently from job listings:
- Signal strength (how strong is the indicator of need?)
- Contact quality (founder direct vs. generic info@ email)
- Company stage (early = more likely to need freelance/contract help)
- No job match score — fit is inferred from company context

---

### New ATS Adapter (Phase 3)

1. Create `job_agent/ats/<name>.py`
2. Subclass `ATSAdapter` from `job_agent.ats.base`:
   ```python
   from job_agent.ats.base import ATSAdapter

   class MyATSAdapter(ATSAdapter):
       def detect(self, apply_url):
           return "myats.com" in apply_url

       def apply(self, job, resume_path, cover_letter):
           # submit and return result dict
           return {"success": True, "adapter": "myats", "external_id": None, "notes": None}
   ```
3. Register in the adapter registry (Phase 3).
4. Add tests in `tests/ats/test_<name>.py`.
