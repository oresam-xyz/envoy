"""
Freelancer.com discovery adapter.

Fetches active freelance projects from the Freelancer.com REST API.

If Freelancer session cookies are stored in CredentialsStore
(freelancer_auth_hash, freelancer_xsrf_token), the adapter runs authenticated
and can fetch per-project bid data (bidder_review_count, bidder_overall_rating).
Without cookies, it falls back to unauthenticated — bid_count is still available
from bid_stats in the project listing response.

Flow:
  1. Map candidate role keywords → skill tag IDs via _SKILL_KEYWORD_MAP
  2. GET /api/projects/0.1/projects/active/?jobs[]={id}&... per skill ID
  3. Filter: local=False, status=active, not expired
  4. Dedup across skill IDs by external_id = "freelancer_{project_id}"
  5. If authenticated + project ≤72h old: fetch top-20 bids for competition signals
  6. Older projects or unauthenticated: bid_count from bid_stats only

Competition signals (job.raw):
  bid_count              int    total bids on project (from bid_stats, no extra API call)
  project_age_hours      float  hours since time_submitted
  recommended_bid        float | None  avg bid amount from bid_stats.bid_avg
  budget_type            "fixed" | "hourly"

Note: Freelancer's bids API only returns bidder details to the project owner —
bidder experience/rating are not accessible via the public API regardless of auth.
bid_count + project_age are the primary competition signals.

Session cookies (freelancer_auth_hash, freelancer_xsrf_token) are stored in
CredentialsStore and injected into requests. They don't unlock bidder data but
may help with rate limits / future authenticated endpoints.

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

from typing import TYPE_CHECKING

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.precheck import safe_key

if TYPE_CHECKING:
    from envoy.llm.client import GroqClient
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.freelancer")

_BASE_URL = "https://www.freelancer.com"
_API_BASE = "https://www.freelancer.com/api/projects/0.1"
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_PAGE_DELAY = 0.3       # seconds between pagination requests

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


def _base_competition(project: dict, age_h: float) -> dict:
    """Build competition signals from project-level bid_stats (no extra API call).

    Bidder experience/rating data is not accessible via the public REST API
    (only visible to the project owner) — bid_count and age are the primary signals.
    """
    bid_stats = project.get("bid_stats") or {}
    return {
        "bid_count": bid_stats.get("bid_count") or 0,
        "project_age_hours": round(age_h, 1),
        "recommended_bid": bid_stats.get("bid_avg"),
        "budget_type": "hourly" if project.get("type") == "hourly" else "fixed",
    }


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

    def __init__(
        self,
        config: AppConfig,
        db: "DatabaseTracker | None" = None,
        llm: "GroqClient | None" = None,
    ) -> None:
        self._config = config
        self._db = db
        self._resolver = None
        if db is not None:
            from envoy.discovery.slug_resolver import SlugResolver
            self._resolver = SlugResolver("freelancer", db, llm)

        # Load session cookies from CredentialsStore — optional, enables bid detail fetch
        cookie_header = self._build_cookie_header()
        self._authenticated = bool(cookie_header)
        if self._authenticated:
            logger.info(
                "Freelancer: running authenticated — bid competitor data enabled",
                extra={"phase": "discovery", "action": "auth_ok"},
            )
        else:
            logger.info(
                "Freelancer: running unauthenticated — bid_count only (run --refresh-cookies to authenticate)",
                extra={"phase": "discovery", "action": "auth_skip"},
            )

        headers: dict[str, str] = {
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
            "Accept-Language": "en-US,en;q=0.9",
        }
        if cookie_header:
            headers["Cookie"] = cookie_header

        self._client = httpx.Client(
            headers=headers,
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

    @staticmethod
    def _build_cookie_header() -> str:
        """Build a Cookie header string from stored credentials, or return empty string."""
        try:
            from envoy.credentials.store import CredentialsStore
            store = CredentialsStore()
            auth_hash = store.get("freelancer_auth_hash")
            xsrf = store.get("freelancer_xsrf_token")
            user_id = store.get("freelancer_user_id")
            if auth_hash and xsrf:
                parts = [
                    f"GETAFREE_AUTH_HASH_V2={auth_hash}",
                    f"XSRF-TOKEN={xsrf}",
                ]
                if user_id:
                    parts.append(f"GETAFREE_USER_ID={user_id}")
                return "; ".join(parts)
        except Exception:
            pass
        return ""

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

        if self._resolver is not None:
            from envoy.candidate.profile import load_profile
            profile = load_profile(self._db)
            if not profile or not profile.roles:
                logger.warning(
                    "Freelancer: no profile/roles available — skipping",
                    extra={"phase": "discovery", "action": "fetch_skip"},
                )
                return []
            slug_strs = self._resolver.get_slugs(profile)
            skill_ids = [int(s) for s in slug_strs if s.isdigit()]
        else:
            search_terms = self._get_search_terms()
            if not search_terms:
                return []
            skill_ids = _keywords_to_skill_ids(search_terms)

        if not skill_ids:
            logger.warning(
                "Freelancer: no skill IDs resolved — skipping",
                extra={"phase": "discovery", "action": "fetch_skip"},
            )
            return []

        logger.info(
            "Freelancer: searching %d skill IDs",
            len(skill_ids),
            extra={"phase": "discovery", "action": "fetch_start"},
        )

        seen_ids: set[str] = set()
        jobs: list[Job] = []

        for skill_id in skill_ids:
            # Pre-check: probe first project ID before full fetch (best-effort;
            # sort order on Freelancer is not guaranteed to be strictly newest-first)
            if self._db is not None:
                current_first_id = self._probe_first_id(skill_id)
                stored_key = f"discovery.freelancer.{skill_id}.last_first_id"
                stored_first_id = self._db.get_setting(stored_key)
                if current_first_id is not None and current_first_id == stored_first_id:
                    logger.info(
                        "Freelancer: skill_id=%d first_id unchanged (%s) — skipping",
                        skill_id, current_first_id,
                        extra={"phase": "discovery", "action": "precheck_skip"},
                    )
                    continue

            skill_jobs = self._fetch_skill(skill_id, fl_cfg.max_pages, fl_cfg.max_jobs)
            for job in skill_jobs:
                if job.external_id not in seen_ids:
                    seen_ids.add(job.external_id)
                    jobs.append(job)

            # State update after successful fetch
            if self._db is not None:
                updated_first_id = self._probe_first_id(skill_id)
                if updated_first_id is not None:
                    self._db.set_setting(f"discovery.freelancer.{skill_id}.last_first_id", updated_first_id)

        logger.info(
            "Freelancer fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ------------------------------------------------------------------
    # Per-skill fetching
    # ------------------------------------------------------------------

    def _probe_first_id(self, skill_id: int) -> str | None:
        """Return the first project ID for a skill ID via a minimal API call.

        Best-effort: Freelancer sort order is not guaranteed to be strictly
        newest-first, so this is an approximation for change detection.
        Returns None on any error so the caller proceeds with the full fetch.
        """
        params = {
            "limit": 1,
            "offset": 0,
            "job_details": "true",
            "jobs[]": skill_id,
        }
        data = self._get_json(f"{_API_BASE}/projects/active/", params)
        if data is not None:
            projects = data.get("result", {}).get("projects", [])
            if projects:
                return str(projects[0].get("id", ""))
        return None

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

        jobs: list[Job] = []
        for project in projects:
            age_h = _project_age_hours(project.get("time_submitted", 0))
            competition = _base_competition(project, age_h)
            job = self._project_to_job(project, age_h, competition)
            if job is not None:
                jobs.append(job)

        return jobs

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
