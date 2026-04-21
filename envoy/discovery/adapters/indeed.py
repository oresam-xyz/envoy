"""
Indeed ZA discovery adapter.

Scrapes za.indeed.com job listings via the persistent Chrome session
(BrowserManager + CDP). No RSS — Indeed removed its public feeds.
The persistent Chrome profile carries the session cookies that prevent
bot-detection challenges on search and detail pages (Level 2 — no
CAPTCHA encountered in testing with a logged-in profile).

Bot level: 2 — persistent Chrome session required; plain httpx is blocked.
Apply mode: manual only — all applications land in awaiting_approval.
             Candidate opens viewjob?jk= and applies via SmartApply or
             the employer's external ATS.

Two-pass approach:
  1. Search page (za.indeed.com/jobs?q={term}&sort=date) — collects jk,
     title, company, location from .job_seen_beacon card containers.
  2. Detail page (/viewjob?jk={jk}) — fetches the full job description
     from #jobDescriptionText for LLM scoring and cover letter generation.

Selectors (verified 2026-04-09):
  - Card container:  .job_seen_beacon
  - Job key (jk):    a[data-jk] inside the container
  - Title:           h2 span or .jcs-JobTitle span inside container
  - Company:         [data-testid="company-name"] inside container
  - Location:        [data-testid="text-location"] inside container
  - Description:     #jobDescriptionText on the /viewjob page

Config (discovery.indeed):
  max_pages: int = 3  — pages per search term (~15 results/page)
  max_jobs:  int = 60 — cap per search term
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import re
from datetime import datetime, timezone
from typing import TYPE_CHECKING
from urllib.parse import quote_plus

from envoy.ats.base import ATSBlockedError
from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager

logger = logging.getLogger("envoy.discovery.adapters.indeed")

_SEARCH_URL = "https://za.indeed.com/jobs"
_DETAIL_URL = "https://za.indeed.com/viewjob?jk={jk}"

# Pagination: Indeed uses ?start=N (increments of 10 per page)
_RESULTS_PER_PAGE = 10

# JS to extract all job cards from the search results page.
# Iterates .job_seen_beacon containers — the outer wrapper for each card.
# data-jk lives on the inner <a> anchor, NOT on the container itself.
_EXTRACT_CARDS_JS = """
() => {
    const beacons = Array.from(document.querySelectorAll('.job_seen_beacon'));
    return beacons.map(card => {
        const anchor = card.querySelector('a[data-jk]');
        const jk = anchor ? anchor.getAttribute('data-jk') : '';
        const titleEl = card.querySelector('h2 span, .jcs-JobTitle span');
        const companyEl = card.querySelector('[data-testid="company-name"]');
        const locationEl = card.querySelector('[data-testid="text-location"]');
        return {
            jk: jk || '',
            title: titleEl ? titleEl.innerText.trim() : '',
            company: companyEl ? companyEl.innerText.trim() : '',
            location: locationEl ? locationEl.innerText.trim() : '',
        };
    }).filter(j => j.jk && j.title);
}
"""

# JS to extract the full job description from a /viewjob page.
_EXTRACT_DESC_JS = """
() => {
    const el = document.getElementById('jobDescriptionText');
    return el ? el.innerText.trim() : '';
}
"""

_CF_TITLES = {"just a moment", "checking your browser", "attention required", "one more step"}

_PAGE_LOAD_TIMEOUT = 25_000   # ms
_SELECTOR_TIMEOUT = 10_000    # ms
_CF_WAIT_TIMEOUT = 90.0       # seconds — matching Upwork

# CF managed challenge button selectors (same set as Upwork)
_CF_BUTTON_SELECTORS = [
    "#challenge-form input[type='button']",
    "input[type='button'][value*='Verify']",
    "input[type='button'][value*='verify']",
    "#challenge-stage input[type='button']",
    "button#challenge-button",
]


def _is_remote(text: str) -> bool:
    lower = text.lower()
    return any(kw in lower for kw in ("remote", "work from home", "wfh", "fully remote"))


@register
class IndeedDiscoveryAdapter(BaseDiscoveryAdapter):
    """Browser-based Indeed ZA job discovery via search results pages.

    Requires BrowserManager (injected automatically by get_enabled_adapters()
    when a ``browser`` parameter is present in __init__).
    """

    name = "indeed"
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
        # Uses persistent Chrome profile — no separate credentials needed
        return False

    _FETCH_TIMEOUT = 300.0  # seconds — cap so a frozen Chrome can't block forever

    def fetch(self) -> list[Job]:
        if self._browser is None:
            logger.warning(
                "IndeedDiscoveryAdapter: BrowserManager not injected — skipping",
                extra={"phase": "discovery", "adapter": "indeed"},
            )
            return []
        try:
            return asyncio.run(asyncio.wait_for(self._async_fetch(), timeout=self._FETCH_TIMEOUT))
        except asyncio.TimeoutError:
            logger.error(
                "Indeed: fetch timed out after %.0fs — Chrome may be frozen",
                self._FETCH_TIMEOUT,
                extra={"phase": "discovery", "adapter": "indeed"},
            )
            return []
        except Exception as exc:
            logger.error(
                "Indeed fetch failed: %s",
                exc,
                extra={"phase": "discovery", "adapter": "indeed"},
            )
            return []

    # ------------------------------------------------------------------
    # Async orchestration
    # ------------------------------------------------------------------

    async def _async_fetch(self) -> list[Job]:
        search_terms = self._get_search_terms()
        if not search_terms:
            logger.debug("No search terms available — skipping Indeed discovery")
            return []

        cfg = self._config.discovery.indeed
        all_jobs: list[Job] = []
        seen_jks: set[str] = set()

        # Health check — detect a frozen Chrome before committing to the full run.
        if not await self._browser.is_responsive(timeout=8.0):  # type: ignore[union-attr]
            logger.warning(
                "Indeed: Chrome is not responding — attempting restart",
                extra={"phase": "discovery", "adapter": "indeed"},
            )
            try:
                await self._browser.restart_chrome()  # type: ignore[union-attr]
            except Exception as exc:
                logger.error(
                    "Indeed: Chrome restart failed (%s) — skipping", exc,
                    extra={"phase": "discovery", "adapter": "indeed"},
                )
                return []
            if not await self._browser.is_responsive(timeout=8.0):  # type: ignore[union-attr]
                logger.error(
                    "Indeed: Chrome still unresponsive after restart — skipping",
                    extra={"phase": "discovery", "adapter": "indeed"},
                )
                return []

        # Allocate a single page for the whole session so CF clearance is retained
        # across search pages and detail fetches.
        page = await self._browser.get_page()  # type: ignore[union-attr]

        # viewjob pages trigger SmartApply popups (window.open) — close immediately
        # since discovery only needs the page source, not the apply flow.
        async def _close_popup(popup) -> None:
            try:
                await popup.close()
            except Exception:
                pass

        page.on("popup", lambda popup: asyncio.ensure_future(_close_popup(popup)))

        # Pre-flight: warm up CF clearance before entering the search loop so we
        # don't pay the challenge wait on every individual page.goto().
        try:
            await page.goto(
                "https://za.indeed.com/",
                timeout=_PAGE_LOAD_TIMEOUT,
                wait_until="domcontentloaded",
            )
            await self._wait_for_cf(page)
            logger.info(
                "Indeed: pre-flight CF check passed",
                extra={"phase": "discovery", "adapter": "indeed", "action": "preflight_ok"},
            )
        except Exception as exc:
            logger.warning(
                "Indeed: pre-flight failed (%s) — proceeding anyway",
                exc,
                extra={"phase": "discovery", "adapter": "indeed", "action": "preflight_failed"},
            )

        for i, term in enumerate(search_terms):
            if i > 0:
                await asyncio.sleep(random.uniform(3.0, 7.0))
            try:
                jobs = await self._fetch_term(page, term, cfg.max_pages, cfg.max_jobs)
                for job in jobs:
                    jk = job.external_id.removeprefix("indeed_")
                    if jk not in seen_jks:
                        seen_jks.add(jk)
                        all_jobs.append(job)
            except ATSBlockedError:
                logger.warning(
                    "Indeed: session blocked — stopping discovery",
                    extra={"phase": "discovery", "adapter": "indeed"},
                )
                break
            except Exception:
                logger.exception(
                    "Indeed fetch failed for term %r",
                    term,
                    extra={"phase": "discovery", "adapter": "indeed", "term": term},
                )

        logger.info(
            "Indeed discovery complete",
            extra={"phase": "discovery", "adapter": "indeed", "count": len(all_jobs)},
        )
        return all_jobs

    async def _fetch_term(self, page, term: str, max_pages: int, max_jobs: int) -> list[Job]:
        """Scrape search pages then fetch descriptions for each result."""
        raw_cards: list[dict] = []

        for page_num in range(max_pages):
            start = page_num * _RESULTS_PER_PAGE
            params = f"q={quote_plus(term)}&sort=date"
            if start > 0:
                params += f"&start={start}"
            url = f"{_SEARCH_URL}?{params}"

            cards = await self._scrape_search_page(page, url)
            if not cards:
                break

            for card in cards:
                if card["jk"] not in {c["jk"] for c in raw_cards}:
                    raw_cards.append(card)
                    if len(raw_cards) >= max_jobs:
                        break

            if len(raw_cards) >= max_jobs:
                break

            # Pause between search pages
            if page_num < max_pages - 1:
                await asyncio.sleep(random.uniform(2.0, 5.0))

        # Detail pass — fetch full description per card
        jobs: list[Job] = []
        for card in raw_cards:
            try:
                description = await self._fetch_description(page, card["jk"])
                job = self._card_to_job(card, description)
                if job:
                    jobs.append(job)
            except Exception:
                logger.debug(
                    "Indeed detail fetch failed for jk=%s", card["jk"],
                    extra={"phase": "discovery", "adapter": "indeed"},
                )
                # Still include the job with empty description rather than drop it
                job = self._card_to_job(card, "")
                if job:
                    jobs.append(job)
            await asyncio.sleep(random.uniform(0.5, 1.5))

        return jobs

    async def _scrape_search_page(self, page, url: str) -> list[dict]:
        """Navigate to a search URL and extract job cards."""
        await asyncio.sleep(random.uniform(0.8, 2.0))
        await page.goto(url, wait_until="domcontentloaded", timeout=_PAGE_LOAD_TIMEOUT)
        await self._wait_for_cf(page)

        # Wait for job cards to render
        try:
            await page.wait_for_selector(".job_seen_beacon", timeout=_SELECTOR_TIMEOUT)
        except Exception:
            logger.debug("No .job_seen_beacon cards found on %s", url)
            return []

        cards: list[dict] = await page.evaluate(_EXTRACT_CARDS_JS)
        return [c for c in cards if c.get("jk") and c.get("title")]

    async def _fetch_description(self, page, jk: str) -> str:
        """Navigate to the viewjob detail page and extract the description."""
        url = _DETAIL_URL.format(jk=jk)
        await page.goto(url, wait_until="domcontentloaded", timeout=_PAGE_LOAD_TIMEOUT)
        await self._wait_for_cf(page)

        # Wait for description to render
        try:
            await page.wait_for_selector("#jobDescriptionText", timeout=8_000)
        except Exception:
            pass

        desc: str = await page.evaluate(_EXTRACT_DESC_JS)
        return desc

    async def _wait_for_cf(self, page) -> None:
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
                raise ATSBlockedError("Indeed: page.title() timed out — Chrome may be frozen")
            except Exception as exc:
                if "execution context" in str(exc).lower():
                    await asyncio.sleep(1.0)
                    continue
                raise

            if any(t in title for t in _CF_TITLES):
                elapsed = _CF_WAIT_TIMEOUT - (deadline - asyncio.get_event_loop().time())

                if not _interactive_attempted and elapsed >= 5.0:
                    _interactive_attempted = True
                    clicked = False
                    for sel in _CF_BUTTON_SELECTORS:
                        try:
                            el = page.locator(sel)
                            if await el.count() > 0:
                                await el.first.click(timeout=3000)
                                logger.debug(
                                    "Indeed: clicked CF managed challenge button: %s", sel,
                                    extra={"phase": "discovery", "adapter": "indeed", "action": "cf_button_click"},
                                )
                                clicked = True
                                await asyncio.sleep(3.0)
                                break
                        except Exception as exc:
                            logger.debug("Indeed: CF button click failed (%s): %s", sel, exc)

                    if not clicked:
                        try:
                            from envoy.captcha.solver import CaptchaSolver, CaptchaSolverError
                            await CaptchaSolver().solve_cloudflare_turnstile(page)
                            await asyncio.sleep(3.0)
                        except Exception as exc:
                            logger.debug("Indeed: Turnstile solver error: %s", exc)

                await asyncio.sleep(1.0)
                continue

            if "blocked" in title or "access denied" in title:
                raise ATSBlockedError(f"Indeed blocked this session: {page.url}")
            return  # cleared or never challenged

        # Timed out — check one last time
        try:
            title = (await asyncio.wait_for(page.title(), timeout=5.0)).lower()
        except asyncio.TimeoutError:
            raise ATSBlockedError("Indeed: page.title() timed out — Chrome may be frozen")
        except Exception as exc:
            if "execution context" in str(exc).lower():
                return
            raise
        if any(t in title for t in _CF_TITLES):
            raise ATSBlockedError("Indeed Cloudflare challenge did not resolve in time")

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get_search_terms(self) -> list[str]:
        if self._db is not None:
            from envoy.candidate.profile import load_profile
            profile = load_profile(self._db)
            if profile and profile.roles:
                return list(profile.roles)
        return []

    def _card_to_job(self, card: dict, description: str) -> Job | None:
        jk = card.get("jk", "").strip()
        title = card.get("title", "").strip()
        if not jk or not title:
            return None

        company_name = card.get("company") or None
        location = card.get("location") or ""
        apply_url = f"https://za.indeed.com/viewjob?jk={jk}"

        return Job(
            title=title,
            company_name=company_name,
            location=location,
            remote=_is_remote(title + " " + location + " " + description),
            salary_min=None,
            salary_max=None,
            currency="ZAR",
            description=description,
            apply_url=apply_url,
            url=apply_url,
            source="indeed",
            external_id=f"indeed_{jk}",
            posted_at=datetime.now(timezone.utc),
        )
