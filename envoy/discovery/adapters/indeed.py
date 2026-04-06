"""
Indeed browser-based discovery adapter — Phase Indeed.

Scrapes the Indeed jobs search page via the persistent Chrome session
(BrowserManager + CDP). No RSS — Indeed removed it. No auth headers needed
since the Chrome profile carries the session cookies that bypass bot detection.

Config: discovery.jobspy.search_terms, discovery.jobspy.location,
        discovery.jobspy.results_wanted (reuses jobspy config)
        discovery.sources.indeed: true

Requires BrowserManager to be injected (done by Orchestrator).
Enable with:
    discovery:
      sources:
        indeed: true
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import random
import re
from datetime import datetime, timezone
from urllib.parse import quote_plus

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.indeed")

_SEARCH_URL = "https://za.indeed.com/jobs"


@register
class IndeedDiscoveryAdapter(BaseDiscoveryAdapter):
    """Browser-based Indeed job discovery via the search results page.

    Uses the persistent Chrome session (BrowserManager) to bypass
    Cloudflare and Indeed's bot detection.
    """

    name = "indeed"

    def __init__(self, config: AppConfig, browser=None) -> None:
        self._config = config
        self._browser = browser  # injected by Orchestrator; None = skip

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        """Scrape Indeed search results for each configured search term."""
        if self._browser is None:
            logger.warning(
                "IndeedDiscoveryAdapter: no BrowserManager injected — skipping",
                extra={"phase": "discovery", "adapter": "indeed"},
            )
            return []

        cfg = self._config.discovery.jobspy
        search_terms = cfg.search_terms or []
        location = cfg.location or ""
        max_per_term = cfg.results_wanted

        if not search_terms:
            logger.debug("No search terms configured — skipping Indeed discovery")
            return []

        all_jobs: list[Job] = []
        seen_urls: set[str] = set()

        for i, term in enumerate(search_terms):
            if i > 0:
                # Pause between search terms — avoids rapid sequential requests
                import time
                time.sleep(random.uniform(3.0, 8.0))
            try:
                jobs = asyncio.run(self._fetch_term(term, location, max_per_term))
                for job in jobs:
                    if job.apply_url not in seen_urls:
                        seen_urls.add(job.apply_url)
                        all_jobs.append(job)
            except Exception:
                logger.exception(
                    "Indeed browser fetch failed for term %r",
                    term,
                    extra={"phase": "discovery", "adapter": "indeed", "term": term},
                )

        logger.info(
            "Indeed discovery complete",
            extra={"phase": "discovery", "adapter": "indeed", "count": len(all_jobs)},
        )
        return all_jobs

    # ------------------------------------------------------------------
    # Async implementation
    # ------------------------------------------------------------------

    async def _fetch_term(self, term: str, location: str, max_results: int) -> list[Job]:
        """Scrape one page of search results for a single term."""
        params = f"q={quote_plus(term)}&sort=date"
        if location:
            params += f"&l={quote_plus(location)}"
        url = f"{_SEARCH_URL}?{params}"

        logger.debug(
            "Fetching Indeed search page",
            extra={"phase": "discovery", "adapter": "indeed", "url": url},
        )

        page = await self._browser.get_page()
        try:
            await asyncio.sleep(random.uniform(0.8, 2.0))  # human-like pacing
            await page.goto(url, wait_until="domcontentloaded", timeout=20000)
            # Wait for job cards to render
            await page.wait_for_selector("a[data-jk]", timeout=10000)

            raw_jobs = await page.evaluate("""
                () => {
                    const cards = Array.from(document.querySelectorAll('a[data-jk]'));
                    return cards.map(a => {
                        const jk = a.getAttribute('data-jk');
                        const titleEl = a.querySelector('[data-testid="jobTitle"], h2 span');
                        const companyEl = document.querySelector(`[data-jk="${jk}"] [data-testid="company-name"]`);
                        const locationEl = document.querySelector(`[data-jk="${jk}"] [data-testid="text-location"]`);
                        const snippetEl = document.querySelector(`[data-jk="${jk}"] [data-testid="job-snippet"]`);
                        return {
                            jk,
                            title: titleEl?.innerText?.trim() || '',
                            company: companyEl?.innerText?.trim() || '',
                            location: locationEl?.innerText?.trim() || '',
                            snippet: snippetEl?.innerText?.trim() || '',
                        };
                    }).filter(j => j.jk && j.title);
                }
            """)

            jobs = []
            for raw in raw_jobs[:max_results]:
                job = self._raw_to_job(raw)
                if job:
                    jobs.append(job)
            return jobs

        except Exception as exc:
            logger.debug("Indeed page scrape failed: %s", exc)
            raise
        finally:
            await page.close()

    def _raw_to_job(self, raw: dict) -> Job | None:
        """Convert a raw DOM-scraped job dict to a Job."""
        jk = raw.get("jk", "").strip()
        title = raw.get("title", "").strip()
        if not jk or not title:
            return None

        apply_url = f"https://za.indeed.com/viewjob?jk={jk}"
        company_name = raw.get("company") or "Unknown"
        location = raw.get("location") or ""
        description = raw.get("snippet") or ""

        url_hash = int(hashlib.sha256(apply_url.encode()).hexdigest()[:12], 16)
        external_id = str(url_hash)

        return Job(
            title=title,
            company_name=company_name,
            location=location,
            remote=_is_remote(title + " " + description),
            salary_min=None,
            salary_max=None,
            currency=None,
            description=description,
            apply_url=apply_url,
            url=apply_url,
            source="indeed",
            external_id=external_id,
            posted_at=datetime.now(timezone.utc),
        )


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _is_remote(text: str) -> bool:
    lower = text.lower()
    return any(kw in lower for kw in ("remote", "work from home", "wfh", "fully remote"))
