"""
Wellfound (formerly AngelList Talent) discovery adapter.

Wellfound is a startup-focused job board. All discovery uses Playwright
(persistent Chrome profile via BrowserManager) because the site is a React
SPA — plain httpx returns a 1.7 KB JavaScript shell, not rendered content.

Bot detection: None on listing/search pages. DataDome only on the native
apply flow (?autoOpenApplication=true) — which this adapter never touches.
Discovery jobs are delivered via ContactLookupProvider → EmailATSAdapter
(mailto: apply path), bypassing the native apply flow entirely.

URL patterns used:
  Remote-only:  https://wellfound.com/role/r/{slug}?page=N
  All locations: https://wellfound.com/role/{slug}?page=N
  Company jobs:  https://wellfound.com/company/{slug}/jobs/{job-id-slug}

Slug resolution order:
  1. wellfound_role_slugs DB cache (keyed on search term)
  2. _STATIC_SLUG_MAP (common role titles mapped at build time)
  3. Playwright autocomplete search → cache result

Apply path:
  ContactLookupProvider runs a 5-step chain (hint → website → GitHub →
  DDG text → pattern guess). If confidence ≥ min_contact_confidence,
  apply_url = "mailto:{email}" feeds the existing EmailATSAdapter.
  If no confident email is found, apply_url falls back to the Wellfound
  job page — job is stored/enriched/scored but not auto-submitted.

Config (discovery.wellfound):
  remote_only:            bool   = True   — use /role/r/ (remote) vs /role/
  max_pages:              int    = 3      — pages per slug (25-30 jobs/page)
  min_contact_confidence: float  = 0.70   — threshold for mailto: apply_url
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from bs4 import BeautifulSoup

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager
    from envoy.enrichment.providers.contact_lookup import ContactLookupProvider

logger = logging.getLogger("envoy.discovery.adapters.wellfound")

_BASE_URL = "https://wellfound.com"
_JOBS_PAGE = f"{_BASE_URL}/jobs"
_ROLE_REMOTE_URL = f"{_BASE_URL}/role/r/{{slug}}"
_ROLE_ALL_URL = f"{_BASE_URL}/role/{{slug}}"

_PAGE_LOAD_TIMEOUT = 30_000   # ms
_SELECTOR_TIMEOUT = 30_000    # ms  — React needs time to hydrate on cold Chrome start
_PAGE_DELAY = 2.0              # seconds between pages (polite crawl)
_CONTACT_TIMEOUT = 30.0        # seconds budget for contact lookup per company

# Job links changed format (confirmed Apr 2026):
#   Old (defunct): /company/{slug}/jobs/{id-slug}
#   New (current):  /jobs/{id}-{title-slug}
_JOB_HREF_RE = re.compile(r"^/jobs/(\d+)-")
_COMPANY_HREF_RE = re.compile(r"^/company/([^/]+)$")

# Salary: "$180K – $250K", "$120k - $180k", "$80,000 - $120,000"
_SALARY_RE = re.compile(r"\$([\d,]+)\s*[Kk]?\s*[-–—]\s*\$([\d,]+)\s*[Kk]?")

# Date: "2 days ago", "1 week ago", "3 months ago", "today", "just now"
_DATE_RE = re.compile(
    r"(\d+)\s*(day|week|month|hour)s?\s*ago|today|just\s*now",
    re.IGNORECASE,
)

# Well-known slug mappings: lowercase search term → Wellfound role slug.
# Only covers common LLM-generated search terms — niche terms fall through to
# Playwright autocomplete discovery.
_STATIC_SLUG_MAP: dict[str, str] = {
    # Core SWE roles
    "software engineer": "software-engineer",
    "software developer": "software-engineer",
    "backend engineer": "backend-engineer",
    "backend developer": "backend-engineer",
    "frontend engineer": "frontend-engineer",
    "frontend developer": "frontend-engineer",
    "full stack engineer": "full-stack-engineer",
    "full-stack engineer": "full-stack-engineer",
    "fullstack engineer": "full-stack-engineer",
    "full stack developer": "full-stack-engineer",
    "senior software engineer": "software-engineer",
    "lead software engineer": "software-engineer",
    "principal engineer": "software-engineer",
    "staff engineer": "software-engineer",
    # Infrastructure / Platform
    "devops engineer": "devops-engineer",
    "site reliability engineer": "site-reliability-engineer",
    "sre": "site-reliability-engineer",
    "platform engineer": "platform-engineer",
    "infrastructure engineer": "infrastructure-engineer",
    "cloud engineer": "cloud-engineer",
    "solutions architect": "solutions-architect",
    # Data
    "data engineer": "data-engineer",
    "data scientist": "data-scientist",
    "machine learning engineer": "machine-learning-engineer",
    "ml engineer": "machine-learning-engineer",
    "ai engineer": "machine-learning-engineer",
    "analytics engineer": "data-engineer",
    # Security
    "security engineer": "security-engineer",
    # Mobile
    "mobile engineer": "mobile-engineer",
    "ios engineer": "ios-engineer",
    "android engineer": "android-engineer",
    # Management / Product
    "engineering manager": "engineering-manager",
    "product manager": "product-manager",
    "technical program manager": "technical-program-manager",
    "product designer": "product-designer",
    "ux designer": "product-designer",
    "qa engineer": "qa-engineer",
    "test engineer": "qa-engineer",
    # BA / Comms
    "business analyst": "business-analyst",
    "technical writer": "technical-writer",
    "solutions engineer": "solutions-engineer",
    "developer advocate": "developer-advocate",
}


@register
class WellfoundAdapter(BaseDiscoveryAdapter):
    """Playwright-based discovery adapter for Wellfound startup job board.

    Requires a persistent Chrome session (BrowserManager). Returns jobs with
    mailto: apply URLs for companies where ContactLookupProvider finds a
    confident contact email.
    """

    name = "wellfound"

    def __init__(
        self,
        config: AppConfig,
        browser: "BrowserManager | None" = None,
        db: "DatabaseTracker | None" = None,
    ) -> None:
        self._config = config
        self._browser = browser
        self._db = db
        self._contact_provider: "ContactLookupProvider | None" = None
        # Cache: company_slug → email so we don't re-lookup same company twice
        self._company_email_cache: dict[str, str | None] = {}

    def requires_credentials(self) -> bool:
        # Uses persistent Chrome profile — no separate credentials needed
        return False

    def fetch(self) -> list[Job]:
        if self._browser is None:
            logger.warning(
                "Wellfound: BrowserManager not injected — skipping (needs Playwright)",
                extra={"phase": "discovery", "action": "fetch_skip"},
            )
            return []
        try:
            return asyncio.run(self._async_fetch())
        except Exception as exc:
            logger.error(
                "Wellfound fetch failed: %s",
                exc,
                extra={"phase": "discovery", "action": "fetch_error"},
            )
            return []

    # ------------------------------------------------------------------
    # Async orchestration
    # ------------------------------------------------------------------

    async def _async_fetch(self) -> list[Job]:
        search_terms = self._get_search_terms()
        if not search_terms:
            return []

        cfg = self._config.discovery.wellfound
        jobs: list[Job] = []
        seen_ids: set[str] = set()

        page = await self._browser.get_page()  # type: ignore[union-attr]

        for i, term in enumerate(search_terms):
            if i > 0:
                await asyncio.sleep(_PAGE_DELAY)

            slug = await self._resolve_slug(term, page)
            if not slug:
                logger.debug("Wellfound: no slug for %r — skipping", term)
                continue

            logger.info(
                "Wellfound: searching slug %r for term %r",
                slug, term,
                extra={"phase": "discovery", "action": "term_search"},
            )

            for page_num in range(1, cfg.max_pages + 1):
                if page_num > 1:
                    await asyncio.sleep(_PAGE_DELAY)

                raw_jobs = await self._fetch_role_page(page, slug, page_num)
                if not raw_jobs:
                    logger.debug(
                        "Wellfound: no jobs on page %d for slug %r — stopping",
                        page_num, slug,
                    )
                    break

                for raw in raw_jobs:
                    ext_id = f"wellfound_{raw['job_id']}"
                    if ext_id in seen_ids:
                        continue
                    seen_ids.add(ext_id)

                    job = self._raw_to_job(raw)
                    jobs.append(job)

        # Enrich jobs with contact emails (batch, deduped by company)
        jobs = self._attach_contacts(jobs)

        logger.info(
            "Wellfound fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ------------------------------------------------------------------
    # Slug resolution
    # ------------------------------------------------------------------

    async def _resolve_slug(self, term: str, page) -> str | None:
        """Return the Wellfound role slug for a search term."""
        term_lower = term.strip().lower()

        # 1. DB cache
        if self._db is not None:
            cached = self._db.get_wellfound_slug(term_lower)
            if cached:
                return cached

        # 2. Static map
        if term_lower in _STATIC_SLUG_MAP:
            slug = _STATIC_SLUG_MAP[term_lower]
            if self._db is not None:
                self._db.set_wellfound_slug(term_lower, slug)
            return slug

        # 3. Try normalised slug directly — navigate and check for job cards
        candidate = re.sub(r"[^a-z0-9]+", "-", term_lower).strip("-")
        if candidate and await self._slug_has_results(page, candidate):
            if self._db is not None:
                self._db.set_wellfound_slug(term_lower, candidate)
            return candidate

        # 4. Playwright autocomplete search
        slug = await self._discover_slug_via_search(page, term)
        if slug:
            if self._db is not None:
                self._db.set_wellfound_slug(term_lower, slug)
            return slug

        logger.debug("Wellfound: no slug found for %r", term)
        return None

    async def _slug_has_results(self, page, slug: str) -> bool:
        """Navigate to role URL and return True if job cards appear."""
        cfg = self._config.discovery.wellfound
        url = (
            _ROLE_REMOTE_URL.format(slug=slug) if cfg.remote_only
            else _ROLE_ALL_URL.format(slug=slug)
        )
        try:
            await page.goto(url, timeout=_PAGE_LOAD_TIMEOUT, wait_until="domcontentloaded")
            # If redirected to the generic /jobs page (not a /role/ URL), slug doesn't exist
            if page.url.rstrip("/") == f"{_BASE_URL}/jobs":
                return False
            await page.wait_for_selector(  # React SPA — allow full hydration time
                'a[href*="/jobs/"]', timeout=_SELECTOR_TIMEOUT
            )
            return True
        except Exception:
            return False

    async def _discover_slug_via_search(self, page, term: str) -> str | None:
        """Use the Wellfound search autocomplete to find a role slug."""
        try:
            await page.goto(_JOBS_PAGE, timeout=_PAGE_LOAD_TIMEOUT, wait_until="domcontentloaded")
            await self._browser.humanize(page, scroll=False)  # type: ignore[union-attr]

            # Try to find a role/title search input
            # Wellfound's search box for role is typically an <input> with placeholder
            # containing "role" or "title" — try several selector patterns
            input_sel = None
            for sel in [
                "input[placeholder*='role' i]",
                "input[placeholder*='title' i]",
                "input[placeholder*='job' i]",
                "input[name*='role' i]",
                "input[name*='q' i]",
            ]:
                try:
                    await page.wait_for_selector(sel, timeout=3000)
                    input_sel = sel
                    break
                except Exception:
                    continue

            if input_sel is None:
                return None

            await page.fill(input_sel, term)
            await asyncio.sleep(1.2)  # wait for autocomplete

            # Look for suggestion anchors that include /role/ in their href
            suggestions = await page.query_selector_all('a[href*="/role/"]')
            for s in suggestions:
                href = await s.get_attribute("href") or ""
                # Extract slug from /role/r/{slug} or /role/{slug}
                slug_m = re.search(r"/role/(?:r/)?([^/?#]+)", href)
                if slug_m:
                    candidate = slug_m.group(1)
                    text = (await s.inner_text()).lower()
                    # Prefer suggestions whose text is close to the search term
                    if any(w in text for w in term.lower().split()):
                        return candidate

            # If no suggestions matched, check if the URL changed after typing
            await asyncio.sleep(0.5)
            current = page.url
            slug_m = re.search(r"/role/(?:r/)?([^/?#]+)", current)
            if slug_m:
                return slug_m.group(1)

        except Exception as exc:
            logger.debug("Wellfound slug discovery failed for %r: %s", term, exc)

        return None

    # ------------------------------------------------------------------
    # Role page scraping
    # ------------------------------------------------------------------

    async def _fetch_role_page(
        self, page, slug: str, page_num: int
    ) -> list[dict]:
        """Navigate to a role page and return raw job dicts."""
        cfg = self._config.discovery.wellfound
        base_url = (
            _ROLE_REMOTE_URL.format(slug=slug) if cfg.remote_only
            else _ROLE_ALL_URL.format(slug=slug)
        )
        url = f"{base_url}?page={page_num}" if page_num > 1 else base_url

        try:
            await page.goto(url, timeout=_PAGE_LOAD_TIMEOUT, wait_until="domcontentloaded")

            # If redirected to the generic /jobs page, we've gone past the last page
            if page.url.rstrip("/") == f"{_BASE_URL}/jobs":
                return []

            # Wellfound is a React SPA — wait for job cards to render.
            # On a cold Chrome start (no cached JS/CSS) this can take 20–25s.
            await page.wait_for_selector(
                'a[href*="/jobs/"]', timeout=_SELECTOR_TIMEOUT
            )
            await self._browser.humanize(page)  # type: ignore[union-attr]

            html = await page.content()
            raw = self._parse_role_page(html)
            logger.debug(
                "Wellfound: page %d of %r → %d listings", page_num, slug, len(raw)
            )
            return raw

        except Exception as exc:
            # Capture page state for diagnosis — helps distinguish bot-block
            # from selector mismatch from slow render
            try:
                actual_url = page.url
                actual_title = await page.title()
            except Exception:
                actual_url = "unknown"
                actual_title = "unknown"
            logger.warning(
                "Wellfound: failed to fetch role page slug=%r page=%d "
                "(actual_url=%r title=%r): %s",
                slug, page_num, actual_url, actual_title, exc,
                extra={"phase": "discovery", "action": "page_error"},
            )
            return []

    def _parse_role_page(self, html: str) -> list[dict]:
        """Parse rendered role page HTML into raw job dicts."""
        soup = BeautifulSoup(html, "html.parser")
        jobs: list[dict] = []
        seen_ids: set[str] = set()

        for a_tag in soup.find_all("a", href=True):
            href = str(a_tag.get("href", ""))
            m = _JOB_HREF_RE.match(href)
            if not m:
                continue

            job_id = m.group(1)

            if job_id in seen_ids:
                continue
            seen_ids.add(job_id)

            title = a_tag.get_text(strip=True)
            if not title or len(title) < 3:
                continue

            # Walk up the DOM to find a container that holds the company link
            # (/company/{slug}) and extract name + company_slug from it
            company_name, container_text, company_slug = self._extract_card_context(
                a_tag, ""
            )

            salary_min, salary_max = _parse_salary(container_text)
            remote = bool(re.search(r"\bremote\b", container_text, re.IGNORECASE))
            posted_at = _parse_date(container_text)

            jobs.append({
                "job_id": job_id,
                "job_url": f"{_BASE_URL}{href}",  # https://wellfound.com/jobs/{id}-{slug}
                "title": title,
                "company_name": company_name,
                "company_slug": company_slug,      # from /company/{slug} link in card
                "salary_min": salary_min,
                "salary_max": salary_max,
                "remote": remote,
                "posted_at": posted_at,
            })

        return jobs

    def _extract_card_context(self, job_a, company_slug: str) -> tuple[str, str, str]:
        """Walk up from job anchor, find card container.

        Returns (company_name, card_text, company_slug).
        company_slug is extracted from the /company/{slug} link found in the card.
        """
        company_name = company_slug.replace("-", " ").title()  # fallback
        container = job_a.parent

        for _ in range(10):
            if container is None or container.name in ("html", "body"):
                break
            # Check for a company-level anchor in this subtree
            comp_a = container.find(
                "a",
                href=lambda h: bool(h and _COMPANY_HREF_RE.match(str(h))),
            )
            if comp_a:
                raw_name = comp_a.get_text(separator=" ", strip=True)
                # Trim trailing metadata like "· 50-200 employees"
                company_name = re.split(r"[·|•]", raw_name)[0].strip() or company_name
                # Extract slug from /company/{slug}
                comp_href = str(comp_a.get("href", ""))
                cm = _COMPANY_HREF_RE.match(comp_href)
                if cm:
                    company_slug = cm.group(1)
                break
            container = container.parent

        # Card text for salary/date/remote extraction
        if container is not None and container.name not in ("html", "body"):
            card_text = container.get_text(separator=" ", strip=True)
        else:
            card_text = ""

        return company_name, card_text, company_slug

    # ------------------------------------------------------------------
    # Contact lookup
    # ------------------------------------------------------------------

    def _attach_contacts(self, jobs: list[Job]) -> list[Job]:
        """Run ContactLookupProvider for each unique company and set apply_url."""
        provider = self._get_contact_provider()
        if provider is None:
            return jobs

        cfg = self._config.discovery.wellfound
        # Gather unique company slugs from jobs
        slug_to_jobs: dict[str, list[Job]] = {}
        for job in jobs:
            slug = job.raw.get("company_slug", "")
            slug_to_jobs.setdefault(slug, []).append(job)

        result_jobs: list[Job] = []
        for slug, company_jobs in slug_to_jobs.items():
            company_name = company_jobs[0].company_name or slug.replace("-", " ").title()

            if slug in self._company_email_cache:
                email = self._company_email_cache[slug]
            else:
                email = self._lookup_contact(provider, company_name, cfg.min_contact_confidence)
                self._company_email_cache[slug] = email

            for job in company_jobs:
                if email:
                    # Rebuild job with mailto: apply_url
                    result_jobs.append(_with_apply_url(job, f"mailto:{email}"))
                else:
                    result_jobs.append(job)

        return result_jobs

    def _lookup_contact(
        self,
        provider: "ContactLookupProvider",
        company_name: str,
        min_confidence: float,
    ) -> str | None:
        """Run ContactLookupProvider synchronously; return email or None."""
        try:
            result = provider.lookup(company_name=company_name)
            if result and result.confidence >= min_confidence:
                logger.debug(
                    "Wellfound contact for %r: %s (%.2f via %s)",
                    company_name, result.email, result.confidence, result.source,
                )
                return result.email
        except Exception as exc:
            logger.debug("Wellfound contact lookup failed for %r: %s", company_name, exc)
        return None

    def _get_contact_provider(self) -> "ContactLookupProvider | None":
        if self._contact_provider is None:
            try:
                from envoy.llm.client import LLMClient
                from envoy.enrichment.providers.contact_lookup import ContactLookupProvider
                llm = LLMClient(self._config.llm.base_url, self._config.llm.model)
                self._contact_provider = ContactLookupProvider(llm)
            except Exception as exc:
                logger.warning(
                    "Wellfound: ContactLookupProvider init failed — jobs will be stored without mailto: URL: %s",
                    exc,
                )
        return self._contact_provider

    # ------------------------------------------------------------------
    # Job construction
    # ------------------------------------------------------------------

    def _raw_to_job(self, raw: dict) -> Job:
        return Job(
            external_id=f"wellfound_{raw['job_id']}",
            source="wellfound",
            title=raw["title"],
            company_name=raw.get("company_name") or "",
            company_domain=None,
            location=None,
            remote=raw.get("remote", False),
            salary_min=raw.get("salary_min"),
            salary_max=raw.get("salary_max"),
            currency="USD" if (raw.get("salary_min") or raw.get("salary_max")) else None,
            salary_period=None,
            description="",
            apply_url=raw["job_url"],   # will be overwritten by _attach_contacts
            url=raw["job_url"],
            tags=[],
            posted_at=raw.get("posted_at"),
            raw={
                "job_id": raw["job_id"],
                "company_slug": raw["company_slug"],
                "job_url": raw["job_url"],
            },
        )

    # ------------------------------------------------------------------
    # Search terms
    # ------------------------------------------------------------------

    def _get_search_terms(self) -> list[str]:
        if self._db is not None:
            from envoy.candidate.profile import load_profile
            profile = load_profile(self._db)
            if profile and profile.roles:
                return list(profile.roles)
        logger.warning(
            "Wellfound: no search terms available — profile missing or empty roles",
            extra={"phase": "discovery", "action": "fetch_skip"},
        )
        return []


# ------------------------------------------------------------------
# Module-level helpers
# ------------------------------------------------------------------

def _parse_salary(text: str) -> tuple[int | None, int | None]:
    """Extract salary range from card text. Handles $180K–$250K style."""
    m = _SALARY_RE.search(text)
    if not m:
        return None, None
    raw_lo = m.group(1).replace(",", "")
    raw_hi = m.group(2).replace(",", "")
    # Check if K suffix is present after each number
    lo = int(raw_lo)
    hi = int(raw_hi)
    src = m.group(0).upper()
    if "K" in src:
        if lo < 2000:
            lo *= 1000
        if hi < 2000:
            hi *= 1000
    return min(lo, hi), max(lo, hi)


def _parse_date(text: str) -> datetime | None:
    """Parse relative date strings into UTC datetime."""
    m = _DATE_RE.search(text)
    if not m:
        return None
    matched = m.group(0).lower()
    if "today" in matched or "just" in matched:
        return datetime.now(timezone.utc)
    n = int(m.group(1))
    unit = m.group(2).lower()
    delta_map = {"hour": timedelta(hours=n), "day": timedelta(days=n),
                 "week": timedelta(weeks=n), "month": timedelta(days=n * 30)}
    delta = delta_map.get(unit, timedelta(days=n))
    return datetime.now(timezone.utc) - delta


def _with_apply_url(job: Job, apply_url: str) -> Job:
    """Return a copy of job with apply_url replaced."""
    return Job(
        external_id=job.external_id,
        source=job.source,
        title=job.title,
        company_name=job.company_name,
        company_domain=job.company_domain,
        location=job.location,
        remote=job.remote,
        salary_min=job.salary_min,
        salary_max=job.salary_max,
        currency=job.currency,
        salary_period=job.salary_period,
        description=job.description,
        apply_url=apply_url,
        url=job.url,
        tags=job.tags,
        posted_at=job.posted_at,
        raw=job.raw,
    )
