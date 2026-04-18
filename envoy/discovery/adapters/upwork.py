"""
Upwork discovery adapter.

Upwork is the world's largest freelance marketplace. Discovery uses Playwright
(persistent Chrome profile via BrowserManager) because the site is a React SPA
— plain httpx hits a Cloudflare JS challenge immediately.

No usable API for job search exists:
  - REST API deprecated December 2024
  - GraphQL API has no job search query (only user data, contracts, messages)
  - RSS feeds deprecated August 2024

Flow:
  1. Load search terms from CandidateProfile.roles
  2. Per term: paginate /nx/jobs/search/?q={term}&sort=recency
  3. Extract job cards from rendered HTML (BeautifulSoup)
  4. Per card: navigate to job detail page for full description
  5. Dedup across terms by external_id = "upwork_{job_id}"

Competition signals (job.raw):
  num_proposals      int    proposals submitted so far (shown on search card)
  project_age_hours  float  hours since posted_at
  rate_type          str    "hourly" | "fixed"
  experience_level   str    "Entry" | "Intermediate" | "Expert"

NOTE: Never auto-submits. Connects cost ~$0.90/proposal (6 Connects × $0.15).
All applications reach awaiting_approval for manual review and submission.
See envoy/ats/upwork.py.

Bot level: 2 — Cloudflare JS challenge auto-resolves with a real Chrome session.
Requires persistent Chrome profile (BrowserManager). No separate credentials needed.

Enable via config:
  discovery:
    sources:
      upwork: true
    upwork:
      max_pages: 3   # pages per search term (~50 jobs/page)
      max_jobs: 60   # cap per search term
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from bs4 import BeautifulSoup

from envoy.ats.base import ATSBlockedError
from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager

logger = logging.getLogger("envoy.discovery.adapters.upwork")

_BASE_URL = "https://www.upwork.com"
_SEARCH_URL = f"{_BASE_URL}/nx/jobs/search/"

_PAGE_LOAD_TIMEOUT = 25_000   # ms — Cloudflare can take a moment
_SELECTOR_TIMEOUT = 15_000    # ms
_PAGE_DELAY = 2.0             # seconds between search pages
_DETAIL_DELAY = 1.0           # seconds between detail page fetches
_CF_WAIT_TIMEOUT = 90.0       # seconds to wait for Cloudflare auto-resolution

# Job URL: /jobs/{title-slug}_~{hex-job-id}/
_JOB_ID_RE = re.compile(r"_~([0-9a-f]+)", re.IGNORECASE)

# Proposals: "Less than 5", "5 to 10", "10 to 15", "15 to 20", "20 to 50", "50+"
_PROPOSALS_RE = re.compile(
    r"(?:Less\s+than\s+5|(\d+)\s*(?:to|-)\s*(\d+)|(\d+)\s*\+)",
    re.IGNORECASE,
)

# Salary / budget: "$50/hr", "$500", "Fixed-price $1,000"
_BUDGET_RE = re.compile(r"\$\s*([\d,]+(?:\.\d+)?)", re.IGNORECASE)

# Relative date: "Posted 2 hours ago", "1 day ago", "3 weeks ago"
_DATE_RE = re.compile(
    r"(\d+)\s*(minute|hour|day|week|month)s?\s*ago|just\s*now|today",
    re.IGNORECASE,
)


@register
class UpworkAdapter(BaseDiscoveryAdapter):
    """Playwright-based discovery adapter for Upwork freelance marketplace.

    Requires a persistent Chrome session (BrowserManager). Returns contract
    jobs stored with competition signals for score cap logic.
    """

    name = "upwork"
    requires_browser = True

    def __init__(
        self,
        config: AppConfig,
        browser: "BrowserManager | None" = None,
        db: "DatabaseTracker | None" = None,
    ) -> None:
        self._config = config
        self._browser = browser
        self._db = db

    def requires_credentials(self) -> bool:
        # Uses persistent Chrome profile — no separate credential entry needed
        return False

    _FETCH_TIMEOUT = 300.0  # seconds — overall cap so a frozen Chrome can't block forever
    # Pre-flight against the search base URL — same CF zone as actual search pages
    _CF_PREFLIGHT_URL = _SEARCH_URL

    def fetch(self) -> list[Job]:
        if self._browser is None:
            logger.warning(
                "Upwork: BrowserManager not injected — skipping (needs Playwright)",
                extra={"phase": "discovery", "action": "fetch_skip"},
            )
            return []
        try:
            return asyncio.run(asyncio.wait_for(self._async_fetch(), timeout=self._FETCH_TIMEOUT))
        except asyncio.TimeoutError:
            logger.error(
                "Upwork: fetch timed out after %.0fs — Chrome may be frozen",
                self._FETCH_TIMEOUT,
                extra={"phase": "discovery", "action": "fetch_timeout"},
            )
            return []
        except Exception as exc:
            logger.error(
                "Upwork fetch failed: %s",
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

        cfg = self._config.discovery.upwork

        # Health check — detect a frozen Chrome before committing 300s of wait.
        if not await self._browser.is_responsive(timeout=8.0):  # type: ignore[union-attr]
            logger.warning(
                "Upwork: Chrome is not responding — attempting restart",
                extra={"phase": "discovery", "action": "chrome_unresponsive"},
            )
            try:
                await self._browser.restart_chrome()  # type: ignore[union-attr]
            except Exception as exc:
                logger.error(
                    "Upwork: Chrome restart failed (%s) — skipping", exc,
                    extra={"phase": "discovery", "action": "chrome_restart_failed"},
                )
                return []
            # Re-check after restart
            if not await self._browser.is_responsive(timeout=8.0):  # type: ignore[union-attr]
                logger.error(
                    "Upwork: Chrome still unresponsive after restart — skipping",
                    extra={"phase": "discovery", "action": "chrome_unresponsive"},
                )
                return []

        page = await self._browser.get_page()  # type: ignore[union-attr]

        # Pre-flight: establish cf_clearance cookie before entering the search loop.
        # Without this, every page.goto() in a fresh Chrome session can trigger CF,
        # and the 45s wait fires per page instead of once up front.
        try:
            await page.goto(
                self._CF_PREFLIGHT_URL,
                timeout=_PAGE_LOAD_TIMEOUT,
                wait_until="domcontentloaded",
            )
            await self._wait_for_cf_clearance(page)
            logger.info(
                "Upwork: pre-flight CF check passed",
                extra={"phase": "discovery", "action": "preflight_ok"},
            )
        except Exception as exc:
            logger.warning(
                "Upwork: pre-flight failed (%s) — proceeding anyway",
                exc,
                extra={"phase": "discovery", "action": "preflight_failed"},
            )

        # Load known Upwork IDs once for the whole run (used for early-exit check)
        known_ids: set[str] = set()
        if self._db is not None:
            known_ids = self._db.get_external_ids_by_source("upwork")

        seen_ids: set[str] = set()
        jobs: list[Job] = []

        for i, term in enumerate(search_terms):
            if i > 0:
                await asyncio.sleep(_PAGE_DELAY)

            logger.info(
                "Upwork: searching term %r",
                term,
                extra={"phase": "discovery", "action": "term_search"},
            )

            term_jobs = await self._fetch_term(page, term, cfg.max_pages, cfg.max_jobs, known_ids)
            for job in term_jobs:
                if job.external_id not in seen_ids:
                    seen_ids.add(job.external_id)
                    jobs.append(job)

        logger.info(
            "Upwork fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ------------------------------------------------------------------
    # Per-term fetching
    # ------------------------------------------------------------------

    async def _fetch_term(
        self, page, term: str, max_pages: int, max_jobs: int,
        known_ids: "set[str] | None" = None,
    ) -> list[Job]:
        stubs: list[dict] = []
        seen_ids: set[str] = set()

        for page_num in range(1, max_pages + 1):
            if page_num > 1:
                await asyncio.sleep(_PAGE_DELAY)

            params = f"q={_quote(term)}&sort=recency&page={page_num}"
            url = f"{_SEARCH_URL}?{params}"

            try:
                await page.goto(url, timeout=_PAGE_LOAD_TIMEOUT, wait_until="domcontentloaded")
                await self._wait_for_cf_clearance(page)

                # Wait for job cards
                try:
                    await page.wait_for_selector(
                        '[data-test="job-tile-list"], [class*="job-tile"]',
                        timeout=_SELECTOR_TIMEOUT,
                    )
                except Exception:
                    logger.debug("Upwork: no job cards on page %d for %r", page_num, term)
                    break

                await self._browser.humanize(page)  # type: ignore[union-attr]
                html = await page.content()

            except ATSBlockedError:
                raise
            except Exception as exc:
                logger.warning(
                    "Upwork: failed to load search page %d for %r: %s",
                    page_num, term, exc,
                    extra={"phase": "discovery", "action": "page_error"},
                )
                break

            page_stubs = _parse_search_page(html)
            if not page_stubs:
                logger.debug("Upwork: no cards parsed on page %d for %r", page_num, term)
                break

            # Early-exit: if all page-1 stubs are already in DB, skip remaining pages
            # Sort is verified newest-first (sort=recency in URL), so this is safe.
            if page_num == 1 and known_ids:
                page1_ids = {s.get("external_id") for s in page_stubs if s.get("external_id")}
                if page1_ids and page1_ids.issubset(known_ids):
                    logger.info(
                        "Upwork: all page-1 stubs for %r already in DB — skipping",
                        term,
                        extra={"phase": "discovery", "action": "precheck_skip"},
                    )
                    break

            new_count = 0
            for stub in page_stubs:
                ext_id = stub.get("external_id")
                if ext_id and ext_id not in seen_ids:
                    seen_ids.add(ext_id)
                    stubs.append(stub)
                    new_count += 1

            logger.debug("Upwork: page %d for %r → %d stubs", page_num, term, new_count)

            if len(stubs) >= max_jobs:
                break

        stubs = stubs[:max_jobs]

        # Detail pass — fetch full description for each stub
        jobs: list[Job] = []
        for stub in stubs:
            try:
                job = await self._fetch_detail(page, stub)
                if job is not None:
                    jobs.append(job)
            except ATSBlockedError:
                raise
            except Exception as exc:
                logger.debug("Upwork: detail fetch failed for %r: %s", stub.get("url"), exc)
            await asyncio.sleep(_DETAIL_DELAY)

        return jobs

    async def _fetch_detail(self, page, stub: dict) -> Job | None:
        """Navigate to the job detail page and build a full Job object."""
        url = stub.get("url")
        if not url:
            return None

        try:
            await page.goto(url, timeout=_PAGE_LOAD_TIMEOUT, wait_until="domcontentloaded")
            await self._wait_for_cf_clearance(page)

            # Wait for description to load
            try:
                await page.wait_for_selector(
                    '[data-test="description"], [class*="description"]',
                    timeout=_SELECTOR_TIMEOUT,
                )
            except Exception:
                pass  # carry on with partial content

            html = await page.content()
        except ATSBlockedError:
            raise
        except Exception as exc:
            logger.debug("Upwork: detail page load failed for %s: %s", url, exc)
            return None

        description = _extract_description(html)
        if not description:
            # Fall back to stub description snippet
            description = stub.get("description_snippet", "")

        if not description:
            return None

        return Job(
            external_id=stub["external_id"],
            source="upwork",
            title=stub["title"],
            company_name="Upwork Client",  # Upwork hides client identity on listing pages
            company_domain=None,
            location="Remote",
            remote=True,
            salary_min=stub.get("salary_min"),
            salary_max=stub.get("salary_max"),
            currency="USD",
            salary_period=stub.get("rate_type"),
            description=description,
            apply_url=url,
            url=url,
            tags=stub.get("tags", []),
            posted_at=stub.get("posted_at"),
            role_type="contract",
            raw={
                "num_proposals": stub.get("num_proposals"),
                "project_age_hours": _age_hours(stub.get("posted_at")),
                "rate_type": stub.get("rate_type"),
                "experience_level": stub.get("experience_level"),
            },
        )

    # ------------------------------------------------------------------
    # Cloudflare handling
    # ------------------------------------------------------------------

    # CF managed challenge button selectors (no sitekey, no Turnstile widget)
    _CF_BUTTON_SELECTORS = [
        "#challenge-form input[type='button']",
        "input[type='button'][value*='Verify']",
        "input[type='button'][value*='verify']",
        "#challenge-stage input[type='button']",
        "button#challenge-button",
    ]

    async def _wait_for_cf_clearance(self, page) -> None:
        """Wait for Cloudflare challenge to resolve.

        Sequence:
          1. 5s passive wait — JS-level auto-resolution with a real Chrome profile.
          2. CF managed challenge button click (no sitekey, just a click-to-verify page).
          3. Turnstile solve via CaptchaSolver if a sitekey widget is present.
          4. Continue polling until _CF_WAIT_TIMEOUT expires.
        """
        deadline = asyncio.get_event_loop().time() + _CF_WAIT_TIMEOUT
        _interactive_attempted = False

        while asyncio.get_event_loop().time() < deadline:
            try:
                title = (await asyncio.wait_for(page.title(), timeout=5.0)).lower()
            except asyncio.TimeoutError:
                raise ATSBlockedError("Upwork: page.title() timed out — Chrome may be frozen")
            except Exception as exc:
                if "execution context" in str(exc).lower():
                    # CF challenge resolved and navigated away mid-title-check — good news
                    await asyncio.sleep(1.0)
                    continue
                raise

            if "just a moment" in title or "challenge" in title:
                elapsed = _CF_WAIT_TIMEOUT - (deadline - asyncio.get_event_loop().time())

                if not _interactive_attempted and elapsed >= 5.0:
                    _interactive_attempted = True
                    # Try CF managed challenge button first (no 2captcha needed)
                    clicked = False
                    for sel in self._CF_BUTTON_SELECTORS:
                        try:
                            el = page.locator(sel)
                            if await el.count() > 0:
                                await el.first.click(timeout=3000)
                                logger.debug(
                                    "Upwork: clicked CF managed challenge button: %s", sel,
                                    extra={"phase": "discovery", "action": "cf_button_click"},
                                )
                                clicked = True
                                await asyncio.sleep(3.0)
                                break
                        except Exception as exc:
                            logger.debug("Upwork: CF button click failed (%s): %s", sel, exc)

                    if not clicked:
                        # Fall back to Turnstile solver (2captcha) if a sitekey widget exists
                        try:
                            from envoy.captcha.solver import CaptchaSolver, CaptchaSolverError
                            await CaptchaSolver().solve_cloudflare_turnstile(page)
                            await asyncio.sleep(3.0)
                        except CaptchaSolverError as exc:
                            logger.warning(
                                "Upwork: Turnstile solve failed: %s",
                                exc,
                                extra={"phase": "discovery", "action": "cf_turnstile_fail"},
                            )
                        except Exception as exc:
                            logger.debug("Upwork: Turnstile solver error: %s", exc)

                await asyncio.sleep(1.0)
                continue

            if "blocked" in title or "access denied" in title:
                raise ATSBlockedError(f"Upwork blocked this session: {page.url}")
            return  # cleared or never challenged

        # Timed out — check one last time
        try:
            title = (await asyncio.wait_for(page.title(), timeout=5.0)).lower()
        except asyncio.TimeoutError:
            raise ATSBlockedError("Upwork: page.title() timed out — Chrome may be frozen")
        except Exception as exc:
            if "execution context" in str(exc).lower():
                return  # navigation in progress — treat as cleared
            raise
        if "just a moment" in title or "challenge" in title:
            raise ATSBlockedError("Upwork Cloudflare challenge did not resolve in time")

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
            "Upwork: no search terms available — profile missing or empty roles",
            extra={"phase": "discovery", "action": "fetch_skip"},
        )
        return []


# ------------------------------------------------------------------
# HTML parsing helpers (module-level, stateless)
# ------------------------------------------------------------------

def _parse_search_page(html: str) -> list[dict]:
    """Parse rendered Upwork search results into raw stub dicts."""
    soup = BeautifulSoup(html, "html.parser")
    stubs: list[dict] = []

    # Job tiles are <article> or <div> elements containing a job link
    # Upwork uses data-test attributes for stable selectors
    for tile in soup.find_all(attrs={"data-test": re.compile(r"job-tile", re.I)}):
        stub = _parse_tile(tile)
        if stub:
            stubs.append(stub)

    # Fallback: look for job links directly if data-test tiles not found
    if not stubs:
        for a in soup.find_all("a", href=re.compile(r"/jobs/.*_~[0-9a-f]+", re.I)):
            href = str(a.get("href", ""))
            job_id = _extract_job_id(href)
            if job_id:
                title = a.get_text(strip=True)
                if title and len(title) > 3:
                    url = href if href.startswith("http") else f"{_BASE_URL}{href}"
                    ext_id = f"upwork_{job_id}"
                    stubs.append({
                        "external_id": ext_id,
                        "title": title,
                        "url": url,
                    })

    return stubs


def _parse_tile(tile) -> dict | None:
    """Extract fields from a single job tile element."""
    # Title and URL from the job link
    job_link = tile.find("a", href=re.compile(r"/jobs/.*_~[0-9a-f]+", re.I))
    if not job_link:
        return None

    href = str(job_link.get("href", ""))
    job_id = _extract_job_id(href)
    if not job_id:
        return None

    title = job_link.get_text(strip=True)
    if not title or len(title) < 3:
        return None

    url = href if href.startswith("http") else f"{_BASE_URL}{href}"
    card_text = tile.get_text(separator=" ", strip=True)

    # Description snippet (first meaningful paragraph-ish text)
    desc_el = tile.find(attrs={"data-test": re.compile(r"descr|description", re.I)})
    description_snippet = desc_el.get_text(separator=" ", strip=True) if desc_el else ""

    # Budget / rate
    salary_min, salary_max, rate_type = _parse_budget(card_text)

    # Proposals
    num_proposals = _parse_proposals(card_text)

    # Experience level
    experience_level = _parse_experience(card_text)

    # Posted at
    posted_at = _parse_date(card_text)

    # Tags / skills
    tags = _parse_tags(tile)

    return {
        "external_id": f"upwork_{job_id}",
        "title": title,
        "url": url,
        "description_snippet": description_snippet,
        "salary_min": salary_min,
        "salary_max": salary_max,
        "rate_type": rate_type,
        "num_proposals": num_proposals,
        "experience_level": experience_level,
        "posted_at": posted_at,
        "tags": tags,
    }


def _extract_description(html: str) -> str:
    """Extract the full job description from a detail page."""
    soup = BeautifulSoup(html, "html.parser")

    # Try data-test attribute first (most stable)
    for selector in [
        {"data-test": re.compile(r"description", re.I)},
        {"class": re.compile(r"description|job-description|air3-rich-text", re.I)},
    ]:
        el = soup.find(attrs=selector)
        if el:
            text = el.get_text(separator="\n", strip=True)
            if len(text) > 100:
                return text

    return ""


def _extract_job_id(href: str) -> str | None:
    """Extract the hex job ID from an Upwork job URL."""
    m = _JOB_ID_RE.search(href)
    return m.group(1) if m else None


def _parse_budget(text: str) -> tuple[int | None, int | None, str]:
    """Return (salary_min, salary_max, rate_type) from card text."""
    rate_type = "fixed"
    if re.search(r"/hr\b|per hour|hourly", text, re.IGNORECASE):
        rate_type = "hourly"

    amounts = _BUDGET_RE.findall(text)
    parsed: list[int] = []
    for a in amounts:
        try:
            parsed.append(int(a.replace(",", "").split(".")[0]))
        except ValueError:
            pass

    if not parsed:
        return None, None, rate_type
    if len(parsed) == 1:
        return parsed[0], parsed[0], rate_type
    return min(parsed), max(parsed), rate_type


def _parse_proposals(text: str) -> int | None:
    """Parse proposals count from card text. Returns midpoint of range, or None."""
    # Look for "Proposals: Less than 5", "5 to 10", "50+"
    m = re.search(
        r"[Pp]roposals?[:\s]+(?:Less\s+than\s+(\d+)|(\d+)\s*(?:to|-)\s*(\d+)|(\d+)\s*\+)",
        text,
    )
    if not m:
        return None
    if m.group(1):     # "Less than N"
        return 0
    if m.group(2) and m.group(3):   # "N to M"
        return (int(m.group(2)) + int(m.group(3))) // 2
    if m.group(4):     # "N+"
        return int(m.group(4))
    return None


def _parse_experience(text: str) -> str:
    """Extract experience level label from card text."""
    for level in ("Expert", "Intermediate", "Entry"):
        if re.search(rf"\b{level}\b", text, re.IGNORECASE):
            return level
    return ""


def _parse_tags(tile) -> list[str]:
    """Extract skill/tag labels from a job tile."""
    tags: list[str] = []
    for el in tile.find_all(attrs={"data-test": re.compile(r"skill|token|tag", re.I)}):
        text = el.get_text(strip=True)
        if text and len(text) < 60:
            tags.append(text)
    return tags[:10]


def _parse_date(text: str) -> datetime | None:
    """Parse a relative date string into a UTC datetime."""
    m = _DATE_RE.search(text)
    if not m:
        return None
    matched = m.group(0).lower()
    if "just now" in matched or "today" in matched:
        return datetime.now(timezone.utc)
    n = int(m.group(1))
    unit = m.group(2).lower()
    delta_map: dict[str, timedelta] = {
        "minute": timedelta(minutes=n),
        "hour":   timedelta(hours=n),
        "day":    timedelta(days=n),
        "week":   timedelta(weeks=n),
        "month":  timedelta(days=n * 30),
    }
    return datetime.now(timezone.utc) - delta_map.get(unit, timedelta(days=n))


def _age_hours(posted_at: datetime | None) -> float | None:
    """Return hours since posted_at, or None if unknown."""
    if posted_at is None:
        return None
    now = datetime.now(timezone.utc)
    delta = now - (posted_at if posted_at.tzinfo else posted_at.replace(tzinfo=timezone.utc))
    return round(delta.total_seconds() / 3600, 1)


def _quote(term: str) -> str:
    """URL-encode a search term (spaces → %20, minimal encoding)."""
    import urllib.parse
    return urllib.parse.quote(term, safe="")
