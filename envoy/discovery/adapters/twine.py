"""
Twine (twine.net) discovery adapter.

Discovers active freelance collaboration projects from the Twine public REST API.
No authentication required for discovery — the API is fully public.

Session cookies (twine_auth_cookie, twine_sid_cookie) are used only to resolve
JWT-wrapped redirect URLs on external job listings. Discovery itself is unauthenticated.

Flow:
  1. Map candidate role keywords → Twine role slugs via _ROLE_SLUG_MAP
  2. GET /api/notices/collaboration?roles[]={slug}&state=active per slug
  3. Filter: active only, not expired, not over pitch limit (for free accounts)
  4. Dedup across role slugs by external_id = "twine_{collab_id}"
  5. For external=false jobs: apply_url = links.ats_main (native Twine ATS)
  6. For external=true jobs: resolve JWT redirect → actual ATS URL

Two job types:
  external=false  native "Easy Apply" via Twine ATS (~20% of listings)
  external=true   scraped from external boards, JWT-wrapped redirect URL (~80%)

Competition signals (job.raw):
  num_of_pitches     int    pitches submitted so far
  no_pitch_limits    bool   True = unlimited applicants (Pro client feature)
  featured           bool   True = boosted listing

Filter at discovery time:
  - Skip if num_of_pitches >= 25 AND NOT no_pitch_limits (free account gate)
  - Skip if expires_at is in the past

NOTE: Never auto-submits. Twine pitches are manual-approve only.
See envoy/ats/twine.py.

Enable via config:
  discovery:
    sources:
      twine: true
    twine:
      max_pages: 3   # pages per role slug (~20 listings/page)
      max_jobs: 60   # cap per role slug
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

logger = logging.getLogger("envoy.discovery.adapters.twine")

_BASE_URL = "https://www.twine.net"
_API_URL = "https://www.twine.net/api/notices/collaboration"
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_PAGE_DELAY = 0.3

_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# Maps lowercase role keywords from CandidateProfile.roles → Twine role slugs.
# Twine organises listings by role category slug (e.g. "developer", "web-developer").
_ROLE_SLUG_MAP: dict[str, list[str]] = {
    "python":           ["developer", "back-end-developer"],
    "javascript":       ["developer", "web-developer", "front-end-developer"],
    "typescript":       ["developer", "web-developer", "front-end-developer"],
    "react":            ["front-end-developer", "web-developer"],
    "vue":              ["front-end-developer", "web-developer"],
    "angular":          ["front-end-developer", "web-developer"],
    "node":             ["back-end-developer", "developer"],
    "golang":           ["back-end-developer", "developer"],
    "rust":             ["back-end-developer", "developer"],
    "java":             ["back-end-developer", "developer"],
    "c#":               ["back-end-developer", "developer"],
    "backend":          ["back-end-developer", "developer"],
    "back-end":         ["back-end-developer", "developer"],
    "frontend":         ["front-end-developer", "web-developer"],
    "front-end":        ["front-end-developer", "web-developer"],
    "fullstack":        ["full-stack-developer", "developer"],
    "full stack":       ["full-stack-developer", "developer"],
    "full-stack":       ["full-stack-developer", "developer"],
    "software":         ["developer", "back-end-developer"],
    "engineer":         ["developer", "back-end-developer"],
    "web developer":    ["web-developer", "developer"],
    "web development":  ["web-developer", "developer"],
    "data":             ["developer", "back-end-developer"],
    "machine learning": ["ai-engineer", "developer"],
    "ai":               ["ai-engineer", "developer"],
    "devops":           ["developer", "back-end-developer"],
    "cloud":            ["developer", "back-end-developer"],
    "mobile":           ["mobile-developer"],
    "ios":              ["mobile-developer"],
    "android":          ["mobile-developer"],
    "wordpress":        ["web-developer", "developer"],
    "shopify":          ["web-developer", "developer"],
}


def _keywords_to_role_slugs(roles: list[str]) -> list[str]:
    """Map candidate role keywords to a deduplicated ordered list of Twine role slugs."""
    slugs: list[str] = []
    seen: set[str] = set()
    for role in roles:
        lower = role.lower()
        for keyword, role_slugs in _ROLE_SLUG_MAP.items():
            if keyword in lower:
                for slug in role_slugs:
                    if slug not in seen:
                        seen.add(slug)
                        slugs.append(slug)
    return slugs


def _is_expired(collab: dict) -> bool:
    """Return True if the collaboration's bidding period has closed."""
    expires_at = collab.get("expires_at")
    if not expires_at:
        return False
    try:
        exp_str = str(expires_at).replace("Z", "+00:00")
        exp_dt = datetime.fromisoformat(exp_str)
        return datetime.now(tz=timezone.utc) > exp_dt
    except (ValueError, AttributeError):
        return False


def _is_pitch_gated(collab: dict) -> bool:
    """Return True if this listing is inaccessible for free accounts.

    Twine free accounts cannot pitch on popular jobs once they reach the
    pitch cap (~25 pitches). Jobs with no_pitch_limits=True are always open.
    """
    if collab.get("no_pitch_limits"):
        return False
    pitches = collab.get("num_of_pitches") or 0
    return pitches >= 25


@register
class TwineAdapter(BaseDiscoveryAdapter):
    """Primary discovery adapter for Twine.net.

    Fetches active collaboration listings via the public REST API.
    No authentication required for discovery — cookies are only used for
    resolving JWT-wrapped external apply URLs.
    """

    name = "twine"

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
            self._resolver = SlugResolver("twine", db, llm)

        cookie_header = self._build_cookie_header()
        self._authenticated = bool(cookie_header)
        if self._authenticated:
            logger.info(
                "Twine: session cookies loaded — external URL resolution enabled",
                extra={"phase": "discovery", "action": "auth_ok"},
            )
        else:
            logger.info(
                "Twine: no session cookies — external jobs will use raw redirect URL",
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
            auth = store.get("twine_auth_cookie")
            sid = store.get("twine_sid_cookie")
            if auth and sid:
                return f"auth={auth}; twine_sid={sid}"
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
            "Twine: no search terms available (profile missing or empty roles) — skipping",
            extra={"phase": "discovery", "action": "fetch_skip"},
        )
        return []

    def fetch(self) -> list[Job]:
        twine_cfg = self._config.discovery.twine

        if self._resolver is not None:
            from envoy.candidate.profile import load_profile
            profile = load_profile(self._db)
            if not profile or not profile.roles:
                logger.warning(
                    "Twine: no profile/roles available — skipping",
                    extra={"phase": "discovery", "action": "fetch_skip"},
                )
                return []
            role_slugs = self._resolver.get_slugs(profile)
        else:
            search_terms = self._get_search_terms()
            if not search_terms:
                return []
            role_slugs = _keywords_to_role_slugs(search_terms)

        if not role_slugs:
            logger.warning(
                "Twine: no role slugs resolved — skipping",
                extra={"phase": "discovery", "action": "fetch_skip"},
            )
            return []

        logger.info(
            "Twine: searching %d role slugs",
            len(role_slugs),
            extra={"phase": "discovery", "action": "fetch_start"},
        )

        seen_ids: set[str] = set()
        jobs: list[Job] = []

        for slug in role_slugs:
            # Pre-check: probe total page count before full fetch
            if self._db is not None:
                current_pages = self._probe_page_count(slug)
                stored_key = f"discovery.twine.{safe_key(slug)}.last_page_count"
                stored_pages = self._db.get_setting(stored_key)
                if current_pages is not None and current_pages == stored_pages:
                    logger.info(
                        "Twine: slug=%r page count unchanged (%d) — skipping",
                        slug, current_pages,
                        extra={"phase": "discovery", "action": "precheck_skip"},
                    )
                    continue

            slug_jobs = self._fetch_slug(slug, twine_cfg.max_pages, twine_cfg.max_jobs)
            for job in slug_jobs:
                if job.external_id not in seen_ids:
                    seen_ids.add(job.external_id)
                    jobs.append(job)

            # Update stored page count after successful fetch
            if self._db is not None:
                updated_pages = self._probe_page_count(slug)
                if updated_pages is not None:
                    self._db.set_setting(f"discovery.twine.{safe_key(slug)}.last_page_count", updated_pages)

        logger.info(
            "Twine fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ------------------------------------------------------------------
    # Per-slug fetching
    # ------------------------------------------------------------------

    def _probe_page_count(self, role_slug: str) -> int | None:
        """Return the total page count for a role slug via a minimal API call.

        Returns None on any error so the caller proceeds with the full fetch.
        """
        params = {
            "roles[]": role_slug,
            "state": "active",
            "limit": 1,
            "page": 1,
            "include_state": 1,
        }
        try:
            data = self._get_json(_API_URL, params)
            if data is not None:
                return data.get("meta", {}).get("pagination", {}).get("total_pages")
        except Exception as exc:
            logger.debug("Twine: probe failed for slug=%r: %s", role_slug, exc)
        return None

    def _fetch_slug(self, role_slug: str, max_pages: int, max_jobs: int) -> list[Job]:
        collabs: list[dict] = []
        page = 1

        for _ in range(max_pages):
            params = {
                "roles[]": role_slug,
                "state": "active",
                "limit": 20,
                "page": page,
                "include_state": 1,
            }
            data = self._get_json(_API_URL, params)
            if data is None:
                break

            page_collabs = data.get("collaborations", [])
            if not page_collabs:
                break

            for c in page_collabs:
                if c.get("active") is False:
                    continue
                if _is_expired(c):
                    continue
                if _is_pitch_gated(c):
                    continue
                collabs.append(c)

            meta = data.get("meta", {})
            pagination = meta.get("pagination", {})
            total_pages = pagination.get("total_pages", 1)
            if page >= total_pages or len(collabs) >= max_jobs:
                break

            page += 1
            time.sleep(_PAGE_DELAY)

        collabs = collabs[:max_jobs]

        jobs: list[Job] = []
        for collab in collabs:
            job = self._collab_to_job(collab)
            if job is not None:
                jobs.append(job)

        return jobs

    def _resolve_external_url(self, jwt_url: str) -> str | None:
        """Follow a JWT-wrapped Twine redirect to the real ATS URL.

        Twine wraps external apply URLs in a click-tracking JWT redirect.
        Returns the resolved destination URL, or None if resolution fails.
        """
        if not jwt_url:
            return None
        try:
            resp = self._client.head(jwt_url, follow_redirects=True, timeout=10.0)
            final_url = str(resp.url)
            if final_url and "twine.net" not in final_url:
                return final_url
            # HEAD may not follow all redirects — fall back to GET
            resp = self._client.get(jwt_url, follow_redirects=True, timeout=10.0)
            final_url = str(resp.url)
            if final_url and "twine.net" not in final_url:
                return final_url
        except Exception as exc:
            logger.debug("Twine: external URL resolution failed for %r: %s", jwt_url, exc)
        return None

    def _collab_to_job(self, c: dict) -> Job | None:
        """Convert a Twine collaboration dict to a Job model."""
        collab_id = c.get("id")
        if not collab_id:
            return None

        # Twine API: text = clean title, spec = full description body
        title = (c.get("text") or "").strip()
        if not title:
            title = (c.get("role") or "").strip()
        if not title:
            return None

        description = (c.get("spec") or "").strip()
        if not description:
            return None

        # Apply URL routing
        links = c.get("links") or {}
        is_external = c.get("external", False)
        if is_external:
            external_url = c.get("external_url") or ""
            resolved = self._resolve_external_url(external_url)
            apply_url = resolved or links.get("main") or f"{_BASE_URL}/projects/{collab_id}"
        else:
            ats_main = links.get("ats_main") or f"/ats/{collab_id}"
            if not ats_main.startswith("http"):
                ats_main = f"{_BASE_URL}{ats_main}"
            apply_url = ats_main

        # Budget
        budget = c.get("budget") or -1
        amount = c.get("amount") or budget
        salary_min = salary_max = (int(amount) if amount and amount > 0 else None)
        currency = (c.get("currency") or "usd").upper()

        # Location — API returns a plain string (e.g. "Cape Town, South Africa")
        location_raw = c.get("location") or ""
        if isinstance(location_raw, dict):
            city = (location_raw.get("city") or "").strip()
            country = (location_raw.get("country") or "").strip()
            location = f"{city}, {country}".strip(", ") if (city or country) else "Remote"
        else:
            location = location_raw.strip() or "Remote"
        remote = bool(c.get("remote", True))

        # Posted at
        posted_at: datetime | None = None
        timestamp = c.get("timestamp")
        if timestamp:
            try:
                posted_at = datetime.fromtimestamp(int(timestamp), tz=timezone.utc)
            except (ValueError, OSError):
                pass

        # Tags: role category
        tags: list[str] = []
        role_tag = (c.get("role") or "").strip()
        if role_tag:
            tags.append(role_tag)

        # Company: Twine only exposes the client's username
        user = c.get("user") or {}
        company_name = (user.get("username") or "").strip()

        raw: dict = {
            "num_of_pitches": c.get("num_of_pitches") or 0,
            "no_pitch_limits": bool(c.get("no_pitch_limits")),
            "featured": bool(c.get("featured")),
        }

        return Job(
            external_id=f"twine_{collab_id}",
            source="twine",
            title=title,
            company_name=company_name,
            company_domain=None,
            location=location,
            remote=remote,
            salary_min=salary_min,
            salary_max=salary_max,
            currency=currency,
            salary_period="fixed",
            description=description,
            apply_url=apply_url,
            url=links.get("main") or apply_url,
            tags=tags,
            posted_at=posted_at,
            role_type="contract",
            raw=raw,
        )

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _get_json(self, url: str, params: dict | None = None) -> dict | None:
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                resp = self._client.get(url, params=params)
                if resp.status_code == 200:
                    return resp.json()
                if 400 <= resp.status_code < 500:
                    logger.warning(
                        "Twine: HTTP %d for %s — not retrying",
                        resp.status_code, url,
                        extra={"phase": "discovery", "action": "http_4xx"},
                    )
                    return None
                logger.warning(
                    "Twine: HTTP %d for %s (attempt %d/%d)",
                    resp.status_code, url, attempt, _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                logger.debug(
                    "Twine: request error attempt %d: %s",
                    attempt, exc,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)

        logger.warning(
            "Twine: all retries exhausted for %s",
            url,
            extra={"phase": "discovery", "action": "retries_exhausted"},
        )
        return None
