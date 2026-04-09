"""
Freelancer.com discovery adapter.

Fetches active freelance projects from the Freelancer.com REST API — no
credentials required (Level 1 — pure httpx, unauthenticated public endpoints).

Flow:
  1. Map candidate role keywords → skill tag IDs via _SKILL_KEYWORD_MAP
  2. GET /api/projects/0.1/projects/active/?jobs[]={id}&... per skill ID
  3. Filter: local=False, status=active, not expired
  4. Dedup across skill IDs by external_id = "freelancer_{project_id}"
  5. For projects posted within last 72h: fetch top-20 bids to compute
     competition signals stored in job.raw
  6. Older projects still stored but competition signal fields will be None

Competition signals (job.raw):
  bid_count              int    total bids on project
  project_age_hours      float  hours since time_submitted
  pct_high_experience    float  fraction of top-20 bidders with 20+ reviews (72h only)
  avg_competitor_rating  float  mean overall rating of top-20 bidders (72h only)
  recommended_bid        float | None  Freelancer's suggested bid amount
  budget_type            "fixed" | "hourly"

NOTE: Never auto-bids. Bidding costs Connects (paid credits). Manual-approve
only — see envoy/ats/freelancer.py.

Enable via config:
  discovery:
    sources:
      freelancer: true
    freelancer:
      max_pages: 3   # pages per skill ID (~100 projects/page)
      max_jobs: 60   # cap per skill ID
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from urllib.parse import urljoin

import httpx

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.freelancer")

_BASE_URL = "https://www.freelancer.com"
_API_BASE = "https://www.freelancer.com/api/projects/0.1"
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_PAGE_DELAY = 0.3       # seconds between pagination requests
_BIDS_DELAY = 0.5       # seconds between per-project bids requests
_RECENCY_GATE_HOURS = 72  # only fetch bids for projects newer than this

_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# Maps lowercase role keywords → Freelancer skill tag IDs.
# Multiple IDs per keyword covers closely related skills on the platform.
_SKILL_KEYWORD_MAP: dict[str, list[int]] = {
    "python":           [13, 113],          # Python, Django
    "javascript":       [9, 500, 759],      # JavaScript, Node.js, React.js
    "typescript":       [9, 500],           # approximate via JS / Node.js
    "react":            [759],              # React.js
    "vue":              [1126],             # Vue.js
    "node":             [500],              # Node.js
    "golang":           [248],              # Go
    "rust":             [1265],             # Rust
    "java":             [7, 116],           # Java, Software Architecture
    "c#":               [106],              # C# .NET
    "machine learning": [292, 761],         # Machine Learning, Data Science
    "data science":     [761],              # Data Science
    "docker":           [1002],             # Docker
    "postgresql":       [607],              # PostgreSQL
    "api":              [1087, 2164, 2165], # API, REST API, GraphQL
    "backend":          [13, 9, 500, 116],  # Python, JS, Node.js, Software Arch
    "fullstack":        [13, 9, 500, 759],  # Python, JS, Node.js, React
    "software":         [116],              # Software Architecture
}


def _keywords_to_skill_ids(roles: list[str]) -> list[int]:
    """Map a list of role search terms to a deduplicated list of skill IDs."""
    skill_ids: set[int] = set()
    for role in roles:
        lower = role.lower()
        for keyword, ids in _SKILL_KEYWORD_MAP.items():
            if keyword in lower:
                skill_ids.update(ids)
    return list(skill_ids)


def _project_age_hours(time_submitted: int) -> float:
    """Return hours since the project was submitted."""
    now = datetime.now(tz=timezone.utc).timestamp()
    return max(0.0, (now - time_submitted) / 3600)


def _is_expired(project: dict) -> bool:
    """Return True if the bidding period has already closed."""
    bid_period = project.get("bidperiod")  # days
    time_submitted = project.get("time_submitted")
    if bid_period is None or time_submitted is None:
        return False
    deadline = time_submitted + bid_period * 86400
    return datetime.now(tz=timezone.utc).timestamp() > deadline


@register
class FreelancerAdapter(BaseDiscoveryAdapter):
    """Primary discovery adapter for Freelancer.com.

    Fetches active projects matching the candidate's skill keywords.
    Competition signals (bid count, competitor quality, project age) are
    fetched for recent projects and stored in job.raw for LLM scoring.
    """

    name = "freelancer"

    def __init__(self, config: AppConfig, db: "DatabaseTracker | None" = None) -> None:
        self._config = config
        self._db = db
        self._client = httpx.Client(
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "application/json",
                "Accept-Language": "en-US,en;q=0.9",
            },
            timeout=_TIMEOUT,
            follow_redirects=True,
        )

    def __del__(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass

    def requires_credentials(self) -> bool:
        return False

    def _get_search_terms(self) -> list[str]:
        if self._db is not None:
            from envoy.candidate.profile import load_profile
            profile = load_profile(self._db)
            if profile and profile.roles:
                return list(profile.roles)
        logger.warning(
            "Freelancer: no search terms available (profile missing or empty roles) — skipping",
            extra={"phase": "discovery", "action": "fetch_skip"},
        )
        return []

    def fetch(self) -> list[Job]:
        fl_cfg = self._config.discovery.freelancer
        search_terms = self._get_search_terms()
        if not search_terms:
            return []

        skill_ids = _keywords_to_skill_ids(search_terms)
        if not skill_ids:
            logger.warning(
                "Freelancer: no skill IDs mapped from roles %r — skipping",
                search_terms,
                extra={"phase": "discovery", "action": "fetch_skip"},
            )
            return []

        logger.info(
            "Freelancer: searching %d skill IDs from %d roles",
            len(skill_ids), len(search_terms),
            extra={"phase": "discovery", "action": "fetch_start"},
        )

        seen_ids: set[str] = set()
        jobs: list[Job] = []

        for skill_id in skill_ids:
            skill_jobs = self._fetch_skill(skill_id, fl_cfg.max_pages, fl_cfg.max_jobs)
            for job in skill_jobs:
                if job.external_id not in seen_ids:
                    seen_ids.add(job.external_id)
                    jobs.append(job)

        logger.info(
            "Freelancer fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ------------------------------------------------------------------
    # Per-skill fetching
    # ------------------------------------------------------------------

    def _fetch_skill(self, skill_id: int, max_pages: int, max_jobs: int) -> list[Job]:
        projects: list[dict] = []
        offset = 0
        limit = 100

        for page in range(max_pages):
            params = {
                "limit": limit,
                "offset": offset,
                "full_description": "true",
                "job_details": "true",
                "jobs[]": skill_id,
            }
            data = self._get_json(f"{_API_BASE}/projects/active/", params)
            if data is None:
                break

            result = data.get("result", {})
            page_projects = result.get("projects", [])
            if not page_projects:
                break

            # Filter: not local-only, not expired
            for p in page_projects:
                if p.get("local", False):
                    continue
                if _is_expired(p):
                    continue
                projects.append(p)

            if len(page_projects) < limit:
                break  # last page

            if len(projects) >= max_jobs:
                break

            offset += limit
            time.sleep(_PAGE_DELAY)

        projects = projects[:max_jobs]

        # Fetch competition signals for recent projects
        jobs: list[Job] = []
        for project in projects:
            age_h = _project_age_hours(project.get("time_submitted", 0))
            competition: dict = self._fetch_competition(project, age_h)
            job = self._project_to_job(project, age_h, competition)
            if job is not None:
                jobs.append(job)

        return jobs

    def _fetch_competition(self, project: dict, age_h: float) -> dict:
        """Fetch bid competition signals for recent projects only."""
        project_id = project.get("id")
        bid_count = project.get("bid_stats", {}).get("bid_count") or 0

        base = {
            "bid_count": bid_count,
            "project_age_hours": round(age_h, 1),
            "pct_high_experience": None,
            "avg_competitor_rating": None,
            "recommended_bid": project.get("bid_stats", {}).get("bid_avg"),
            "budget_type": "hourly" if project.get("type") == "hourly" else "fixed",
        }

        if age_h > _RECENCY_GATE_HOURS:
            # Older project — skip bids API call, save quota
            return base

        if not project_id or not bid_count:
            return base

        # Fetch top-20 bids
        params = {
            "limit": 20,
            "order_by": "recommended",
            "webapp": "1",
            "compact": "true",
        }
        data = self._get_json(f"{_API_BASE}/projects/{project_id}/bids/", params)
        time.sleep(_BIDS_DELAY)

        if data is None:
            return base

        bids = data.get("result", {}).get("bids", [])
        if not bids:
            return base

        # Compute competitor experience signals from bid data
        high_exp_count = 0
        ratings: list[float] = []

        for bid in bids:
            bidder = bid.get("bidder_details") or {}
            if not bidder:
                continue

            # Review count as proxy for experience
            review_count = bidder.get("reviews", {}).get("reviews_count", 0) or 0
            if review_count >= 20:
                high_exp_count += 1

            # Overall rating
            rating = bidder.get("reviews", {}).get("overall") or 0
            if rating > 0:
                ratings.append(float(rating))

        if bids:
            base["pct_high_experience"] = round(high_exp_count / len(bids), 3)
        if ratings:
            base["avg_competitor_rating"] = round(sum(ratings) / len(ratings), 2)

        return base

    def _project_to_job(self, p: dict, age_h: float, competition: dict) -> Job | None:
        """Convert a Freelancer project dict to a Job model."""
        project_id = p.get("id")
        if not project_id:
            return None

        seo_url = p.get("seo_url") or f"project/{project_id}"
        apply_url = f"{_BASE_URL}/projects/{seo_url}"

        title = p.get("title", "").strip()
        if not title:
            return None

        description = (p.get("description") or "").strip()
        if not description:
            return None

        # Budget
        budget = p.get("budget") or {}
        salary_min = budget.get("minimum")
        salary_max = budget.get("maximum")
        currency_obj = p.get("currency") or {}
        currency = currency_obj.get("code") or "USD"

        # Period
        project_type = p.get("type", "fixed")
        salary_period = "hourly" if project_type == "hourly" else "fixed"

        # Tags from skill objects
        tags: list[str] = [j["name"] for j in (p.get("jobs") or []) if j.get("name")]

        # Posted at
        time_submitted = p.get("time_submitted")
        posted_at: datetime | None = None
        if time_submitted:
            posted_at = datetime.fromtimestamp(time_submitted, tz=timezone.utc)

        return Job(
            external_id=f"freelancer_{project_id}",
            source="freelancer",
            title=title,
            company_name="",            # Freelancer hides client identity by design
            company_domain=None,
            location="Remote",
            remote=True,
            salary_min=int(salary_min) if salary_min is not None else None,
            salary_max=int(salary_max) if salary_max is not None else None,
            currency=currency,
            salary_period=salary_period,
            description=description,
            apply_url=apply_url,
            url=apply_url,
            tags=tags,
            posted_at=posted_at,
            role_type="contract",       # all Freelancer projects are contract/freelance
            raw=competition,
        )

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _get_json(self, url: str, params: dict | None = None) -> dict | None:
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                resp = self._client.get(url, params=params)
                if resp.status_code == 200:
                    data = resp.json()
                    if data.get("status") == "success":
                        return data
                    logger.debug(
                        "Freelancer: API error status=%r for %s",
                        data.get("status"), url,
                        extra={"phase": "discovery", "action": "api_error"},
                    )
                    return None
                if 400 <= resp.status_code < 500:
                    logger.warning(
                        "Freelancer: HTTP %d for %s — not retrying",
                        resp.status_code, url,
                        extra={"phase": "discovery", "action": "http_4xx"},
                    )
                    return None
                logger.warning(
                    "Freelancer: HTTP %d for %s (attempt %d/%d)",
                    resp.status_code, url, attempt, _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                logger.debug(
                    "Freelancer: request error attempt %d: %s",
                    attempt, exc,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)

        logger.warning(
            "Freelancer: all retries exhausted for %s",
            url,
            extra={"phase": "discovery", "action": "retries_exhausted"},
        )
        return None
