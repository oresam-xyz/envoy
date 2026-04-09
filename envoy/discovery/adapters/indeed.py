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

_CF_TITLES = {"just a moment", "checking your browser", "attention required"}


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

    def fetch(self) -> list[Job]:
        if self._browser is None:
            logger.warning(
                "IndeedDiscoveryAdapter: BrowserManager not injected — skipping",
                extra={"phase": "discovery", "adapter": "indeed"},
            )
            return []
        try:
            return asyncio.run(self._async_fetch())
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

        for i, term in enumerate(search_terms):
            if i > 0:
                await asyncio.sleep(random.uniform(3.0, 7.0))
            try:
                jobs = await self._fetch_term(term, cfg.max_pages, cfg.max_jobs)
                for job in jobs:
                    jk = job.external_id.removeprefix("indeed_")
                    if jk not in seen_jks:
                        seen_jks.add(jk)
                        all_jobs.append(job)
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

    async def _fetch_term(self, term: str, max_pages: int, max_jobs: int) -> list[Job]:
        """Scrape search pages then fetch descriptions for each result."""
        raw_cards: list[dict] = []

        for page_num in range(max_pages):
            start = page_num * _RESULTS_PER_PAGE
            params = f"q={quote_plus(term)}&sort=date"
            if start > 0:
                params += f"&start={start}"
            url = f"{_SEARCH_URL}?{params}"

            cards = await self._scrape_search_page(url)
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
                description = await self._fetch_description(card["jk"])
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

    async def _scrape_search_page(self, url: str) -> list[dict]:
        """Navigate to a search URL and extract job cards."""
        page = await self._browser.get_page()  # type: ignore[union-attr]
        try:
            await asyncio.sleep(random.uniform(0.8, 2.0))
            await page.goto(url, wait_until="domcontentloaded", timeout=20_000)
            await self._wait_for_cf(page)

            # Wait for job cards to render
            try:
                await page.wait_for_selector(".job_seen_beacon", timeout=10_000)
            except Exception:
                logger.debug("No .job_seen_beacon cards found on %s", url)
                return []

            cards: list[dict] = await page.evaluate(_EXTRACT_CARDS_JS)
            return [c for c in cards if c.get("jk") and c.get("title")]
        finally:
            await page.close()

    async def _fetch_description(self, jk: str) -> str:
        """Navigate to the viewjob detail page and extract the description."""
        url = _DETAIL_URL.format(jk=jk)
        page = await self._browser.get_page()  # type: ignore[union-attr]
        try:
            await page.goto(url, wait_until="domcontentloaded", timeout=20_000)
            await self._wait_for_cf(page)

            # Wait for description to render
            try:
                await page.wait_for_selector("#jobDescriptionText", timeout=8_000)
            except Exception:
                pass

            desc: str = await page.evaluate(_EXTRACT_DESC_JS)
            return desc
        finally:
            await page.close()

    async def _wait_for_cf(self, page, timeout: float = 20.0) -> None:
        """Wait for a Cloudflare JS challenge to auto-resolve if present."""
        import time as _time
        deadline = _time.monotonic() + timeout
        while _time.monotonic() < deadline:
            try:
                title = (await page.title()).lower()
            except Exception:
                break
            if not any(t in title for t in _CF_TITLES):
                break
            await asyncio.sleep(1.0)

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
