"""
Truelancer discovery adapter.

Fetches active freelance projects from the Truelancer public REST API.
No authentication, no browser — Level 1 (plain httpx).

API:
  Listing: GET https://api.truelancer.com/api/v1/projects
             ?skillName={slug}&listType=skill&page=N
           → 15 results/page, paginated via next_page_url
  Detail:  GET https://api.truelancer.com/api/v1/projects/{id}
           → job["description"] contains the full (untruncated) description

Flow:
  1. Map candidate role keywords → Truelancer skill slugs via _SKILL_SLUG_MAP
  2. Paginate listing API per slug, dedup by external_id = "truelancer_{id}"
  3. Fetch detail API for each new project to get full description
  4. Build Job objects with competition signals in raw{}

Competition signals (job.raw):
  bid_count          int    total proposals on the project
  project_age_hours  float  hours since created_at
  budget_type        str    "fixed" | "hourly"

NOTE: Never auto-submits. Bidding requires Truelancer credits and manual review.
All applications land in awaiting_approval. See envoy/ats/truelancer.py.

Enable via config:
  discovery:
    sources:
      truelancer: true
    truelancer:
      max_pages: 3   # pages per skill slug (~15 projects/page)
      max_jobs: 60   # cap per skill slug
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone

import httpx

from typing import TYPE_CHECKING

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.precheck import safe_key
from envoy.discovery.schemas import Job

if TYPE_CHECKING:
    from envoy.llm.client import GroqClient

logger = logging.getLogger("envoy.discovery.adapters.truelancer")

_API_BASE = "https://api.truelancer.com/api/v1/projects"
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_PAGE_DELAY = 0.3        # seconds between pagination requests
_DETAIL_DELAY = 0.3      # seconds between detail fetches

_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# Maps lowercase role keywords → Truelancer skill slugs.
# A keyword may map to multiple slugs (tried in order, deduplicated by project ID).
_SKILL_SLUG_MAP: dict[str, list[str]] = {
    "python":             ["python"],
    "javascript":         ["javascript"],
    "typescript":         ["typescript"],
    "react":              ["react", "reactjs"],
    "vue":                ["vuejs"],
    "node":               ["nodejs"],
    "nodejs":             ["nodejs"],
    "fastapi":            ["fastapi"],
    "django":             ["django"],
    "flask":              ["flask"],
    "golang":             ["golang"],
    "go":                 ["golang"],
    "rust":               ["rust"],
    "java":               ["java"],
    "c#":                 ["asp-net"],
    ".net":               ["asp-net"],
    "machine learning":   ["machine-learning"],
    "data science":       ["data-science"],
    "aws":                ["amazon-web-services"],
    "docker":             ["docker"],
    "kubernetes":         ["kubernetes"],
    "postgresql":         ["postgresql"],
    "sql":                ["sql"],
    "graphql":            ["graphql"],
    "devops":             ["devops", "docker"],
    "backend":            ["python", "nodejs"],
    "frontend":           ["reactjs", "javascript"],
    "full stack":         ["reactjs", "nodejs"],
    "fullstack":          ["reactjs", "nodejs"],
    "software engineer":  ["python", "javascript"],
    "software developer": ["python", "javascript"],
    "web developer":      ["javascript", "reactjs"],
    "web development":    ["javascript", "reactjs"],
    "api":                ["python", "nodejs"],
}


def _keywords_to_slugs(roles: list[str]) -> list[str]:
    """Map role search terms to a deduplicated ordered list of skill slugs."""
    seen: set[str] = set()
    slugs: list[str] = []
    for role in roles:
        lower = role.lower()
        matched = False
        for keyword, slug_list in _SKILL_SLUG_MAP.items():
            if keyword in lower:
                for s in slug_list:
                    if s not in seen:
                        seen.add(s)
                        slugs.append(s)
                matched = True
        if not matched:
            # Use the role keyword directly as a slug (lowercase, spaces → hyphens)
            slug = lower.replace(" ", "-")
            if slug not in seen:
                seen.add(slug)
                slugs.append(slug)
    return slugs


def _project_age_hours(created_at: str) -> float:
    """Return hours since the project was created."""
    try:
        dt = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        now = datetime.now(tz=timezone.utc)
        return max(0.0, (now - dt).total_seconds() / 3600)
    except Exception:
        return 0.0


@register
class TruelancerAdapter(BaseDiscoveryAdapter):
    """Primary discovery adapter for Truelancer.com.

    Fetches active projects matching the candidate's skill keywords via
    the public REST API — no authentication, no browser required.
    Competition signals (bid count, project age) are stored in job.raw.
    """

    name = "truelancer"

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
            self._resolver = SlugResolver("truelancer", db, llm)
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

    def fetch(self) -> list[Job]:
        cfg = self._config.discovery.truelancer

        if self._resolver is not None:
            from envoy.candidate.profile import load_profile
            profile = load_profile(self._db)
            if not profile or not profile.roles:
                logger.warning(
                    "Truelancer: no profile/roles available — skipping",
                    extra={"phase": "discovery", "action": "fetch_skip"},
                )
                return []
            slugs = self._resolver.get_slugs(profile)
        else:
            roles = self._get_search_terms()
            if not roles:
                return []
            slugs = _keywords_to_slugs(roles)

        logger.info(
            "Truelancer: searching %d skill slugs",
            len(slugs),
            extra={"phase": "discovery", "action": "slug_map"},
        )

        # Pass 1 — collect raw project stubs from the listing API
        seen_ids: set[str] = set()
        stubs: list[dict] = []

        for slug in slugs:
            # Pre-check: probe first project ID before full fetch (best-effort;
            # Truelancer sort order is not guaranteed to be strictly newest-first)
            if self._db is not None:
                current_first_id = self._probe_first_id(slug)
                stored_key = f"discovery.truelancer.{safe_key(slug)}.last_first_id"
                stored_first_id = self._db.get_setting(stored_key)
                if current_first_id is not None and current_first_id == stored_first_id:
                    logger.info(
                        "Truelancer: slug=%r first_id unchanged (%s) — skipping",
                        slug, current_first_id,
                        extra={"phase": "discovery", "action": "precheck_skip"},
                    )
                    continue

            slug_stubs = self._fetch_slug(slug, cfg.max_pages, cfg.max_jobs)
            for s in slug_stubs:
                ext_id = f"truelancer_{s['id']}"
                if ext_id not in seen_ids:
                    seen_ids.add(ext_id)
                    stubs.append(s)

            # State update after successful fetch
            if self._db is not None:
                updated_first_id = self._probe_first_id(slug)
                if updated_first_id is not None:
                    self._db.set_setting(f"discovery.truelancer.{safe_key(slug)}.last_first_id", updated_first_id)

        logger.info(
            "Truelancer: collected %d unique project stubs across %d slugs",
            len(stubs), len(slugs),
            extra={"phase": "discovery", "action": "listing_complete", "count": len(stubs)},
        )

        # Pass 2 — fetch full description from detail API for each stub
        jobs: list[Job] = []
        for stub in stubs:
            job = self._build_job(stub)
            if job is not None:
                jobs.append(job)
            time.sleep(_DETAIL_DELAY)

        logger.info(
            "Truelancer fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _get_search_terms(self) -> list[str]:
        if self._db is not None:
            from envoy.candidate.profile import load_profile
            profile = load_profile(self._db)
            if profile and profile.roles:
                return list(profile.roles)
        logger.warning(
            "Truelancer: no search terms (profile missing or empty roles) — skipping",
            extra={"phase": "discovery", "action": "fetch_skip"},
        )
        return []

    def _probe_first_id(self, slug: str) -> str | None:
        """Return the first project ID for a slug via a minimal API call.

        Best-effort: Truelancer sort order is not guaranteed to be strictly
        newest-first, so this is an approximation for change detection.
        Returns None on any error so the caller proceeds with the full fetch.
        """
        params = {"skillName": slug, "listType": "skill", "page": "1"}
        try:
            data = self._api_get(_API_BASE, params)
            if data is not None:
                projects_data = data.get("projects") or {}
                batch = projects_data.get("data") or []
                if batch:
                    return str(batch[0].get("id", ""))
        except Exception as exc:
            logger.debug("Truelancer: probe failed for slug=%r: %s", slug, exc)
        return None

    def _fetch_slug(self, slug: str, max_pages: int, max_jobs: int) -> list[dict]:
        """Fetch listing pages for one skill slug. Returns raw project dicts."""
        stubs: list[dict] = []
        page = 1

        while page <= max_pages and len(stubs) < max_jobs:
            params = {
                "skillName": slug,
                "listType": "skill",
                "page": str(page),
            }
            data = self._api_get(_API_BASE, params)
            if data is None:
                break

            projects_data = data.get("projects") or {}
            batch = projects_data.get("data") or []
            if not batch:
                break

            for p in batch:
                # Skip private/NDA-gated and inactive projects
                if p.get("addon_private") == 1:
                    continue
                if p.get("status") != 2:
                    continue
                stubs.append(p)

            if len(stubs) >= max_jobs:
                break

            # Stop if no next page
            if not projects_data.get("next_page_url"):
                break

            page += 1
            time.sleep(_PAGE_DELAY)

        logger.debug(
            "Truelancer: slug=%r → %d stubs (pages fetched: %d)",
            slug, len(stubs), page,
            extra={"phase": "discovery", "action": "slug_complete"},
        )
        return stubs[:max_jobs]

    def _build_job(self, stub: dict) -> Job | None:
        """Fetch full description from detail API and build a Job object."""
        project_id = stub["id"]

        # Fetch detail for full description
        detail_data = self._api_get(f"{_API_BASE}/{project_id}")
        full_description: str = stub.get("description", "") or ""

        if detail_data is not None:
            job_detail = detail_data.get("job") or {}
            full_desc = job_detail.get("description", "") or ""
            if len(full_desc) > len(full_description):
                full_description = full_desc

        # Skills as tags
        skills = stub.get("skills") or []
        tags = [s["name"] for s in skills if s.get("name")]

        # Budget / salary
        budget = stub.get("budget")
        salary_min = int(budget) if budget else None
        salary_max = salary_min
        currency = stub.get("currency") or "USD"
        salary_period = "hourly" if stub.get("jobtype") == 1 else "fixed"

        # Age for competition signal
        created_at = stub.get("created_at") or ""
        age_h = _project_age_hours(created_at)

        # Posted at
        posted_at: datetime | None = None
        if created_at:
            try:
                posted_at = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
            except Exception:
                posted_at = None

        return Job(
            external_id=f"truelancer_{project_id}",
            source="truelancer",
            title=stub.get("title", ""),
            company_name="",            # client identity hidden on Truelancer
            company_domain=None,
            location="Remote",
            remote=True,
            salary_min=salary_min,
            salary_max=salary_max,
            currency=currency,
            salary_period=salary_period,
            description=full_description,
            apply_url=stub.get("link", ""),
            url=stub.get("link", ""),
            tags=tags,
            posted_at=posted_at,
            role_type="contract",
            raw={
                "bid_count": stub.get("total_proposals") or 0,
                "project_age_hours": round(age_h, 1),
                "budget_type": salary_period,
                "hiring_type": stub.get("hiring_type"),
                "category_id": stub.get("category_id"),
            },
        )

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _api_get(self, url: str, params: dict | None = None) -> dict | None:
        """GET a Truelancer API endpoint, return parsed JSON or None on failure."""
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                resp = self._client.get(url, params=params)
                if resp.status_code == 200:
                    return resp.json()
                if 400 <= resp.status_code < 500:
                    logger.warning(
                        "Truelancer: HTTP %d for %s — not retrying",
                        resp.status_code, url,
                        extra={"phase": "discovery", "action": "http_4xx"},
                    )
                    return None
                logger.warning(
                    "Truelancer: HTTP %d for %s (attempt %d/%d)",
                    resp.status_code, url, attempt, _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                logger.debug(
                    "Truelancer: request error attempt %d: %s",
                    attempt, exc,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)

        logger.warning(
            "Truelancer: all retries exhausted for %s",
            url,
            extra={"phase": "discovery", "action": "retries_exhausted"},
        )
        return None
