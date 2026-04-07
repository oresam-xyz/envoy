"""
RemoteOK discovery adapter.

Fetches all current remote job listings from the public RemoteOK JSON API.
No authentication required. Single HTTP call returns all listings (~300–500).

API: https://remoteok.com/api

Apply URL resolution
--------------------
The RemoteOK API only exposes its own listing-page URL as the apply URL.
The real employer ATS URL (e.g. boards.greenhouse.io/...) is only revealed
by JavaScript when a user clicks "Apply now". If a BrowserManager is injected,
the adapter resolves each job's real apply URL at fetch time using Playwright,
checking the DB first so already-resolved jobs are never re-fetched.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import replace
from datetime import datetime, timezone
from typing import TYPE_CHECKING

import httpx

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.discovery.adapters.remoteok")

_API_URL = "https://remoteok.com/api"
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_USER_AGENT = "envoy-job-agent/1.0 (personal job search automation)"

# Selectors tried in order to find the employer's Apply button on the listing page.
_APPLY_SELECTORS = ["a.apply[href]", "a[data-url]", "a.apply", "[class*='apply-button']"]


@register
class RemoteOKAdapter(BaseDiscoveryAdapter):
    name = "remoteok"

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
        return False

    def fetch(self) -> list[Job]:
        logger.debug(
            "RemoteOK fetch starting",
            extra={"phase": "discovery", "action": "fetch_start"},
        )

        raw_data = self._fetch_with_retry()
        if raw_data is None:
            return []

        # First element is a legal notice object — skip it
        job_dicts = [item for item in raw_data if isinstance(item, dict) and "id" in item]

        jobs: list[Job] = []
        seen_ids: set[str] = set()
        for raw in job_dicts:
            job = self._normalise(raw)
            if job is None:
                continue
            if job.external_id in seen_ids:
                continue
            seen_ids.add(job.external_id)
            jobs.append(job)

        if self._browser:
            jobs = self._resolve_apply_urls(jobs)

        logger.info(
            "RemoteOK fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ------------------------------------------------------------------
    # Apply URL resolution
    # ------------------------------------------------------------------

    def _resolve_apply_urls(self, jobs: list[Job]) -> list[Job]:
        """Resolve opaque remoteok.com/l/{id} apply URLs to real employer URLs.

        Skips jobs whose apply_url is already resolved (cached in DB).
        Processes remaining jobs sequentially via Playwright.
        """
        # Build a cache of already-resolved URLs from the DB so we don't
        # open a browser tab for jobs we've seen before.
        resolved_cache: dict[str, str] = {}
        if self._db:
            try:
                rows = self._db._conn.execute(
                    "SELECT external_id, apply_url FROM jobs WHERE source = 'remoteok'"
                ).fetchall()
                for row in rows:
                    url = row["apply_url"] or ""
                    if url and "remoteok.com" not in url.lower():
                        resolved_cache[row["external_id"]] = url
            except Exception:
                pass

        result: list[Job] = []
        for job in jobs:
            cached = resolved_cache.get(job.external_id)
            if cached:
                result.append(replace(job, apply_url=cached))
                continue

            real_url = self._resolve_single(job)
            if real_url:
                result.append(replace(job, apply_url=real_url))
            else:
                result.append(job)

        return result

    def _resolve_single(self, job: Job) -> str | None:
        """Resolve one job's apply URL via Playwright. Returns None on failure."""
        listing_url = (job.url or "").strip()
        if not listing_url:
            return None
        try:
            resolved = asyncio.get_event_loop().run_until_complete(
                self._resolve_async(listing_url)
            )
        except Exception:
            logger.debug(
                "apply_url resolution failed for %s", job.external_id, exc_info=True
            )
            return None
        if not resolved or "remoteok.com" in resolved.lower():
            return None
        logger.debug(
            "Resolved apply_url for %s: %r → %r", job.external_id, job.apply_url, resolved
        )
        return resolved

    async def _resolve_async(self, listing_url: str) -> str | None:
        """Load the listing page and extract the real employer apply URL.

        Strategy:
        1. Check for a direct href on the Apply element (no click needed).
        2. Fall back to clicking Apply and capturing the popup tab URL.
        """
        page = await self._browser.get_page()
        await page.goto(listing_url, wait_until="networkidle", timeout=20_000)

        # Fast path: href already in DOM after JS renders
        for selector in _APPLY_SELECTORS:
            el = await page.query_selector(selector)
            if el is None:
                continue
            href = (
                await el.get_attribute("href")
                or await el.get_attribute("data-url")
                or ""
            )
            if href.startswith("http") and "remoteok.com" not in href.lower():
                return href
            # Found the button but href isn't useful — try click path
            try:
                async with page.expect_popup(timeout=8_000) as popup_info:
                    await el.click()
                popup = await popup_info.value
                url = popup.url
                if url and "remoteok.com" not in url.lower():
                    return url
            except Exception:
                pass
            break  # tried the first matching element — don't loop through all selectors

        return None

    # ------------------------------------------------------------------
    # HTTP fetch
    # ------------------------------------------------------------------

    def _fetch_with_retry(self) -> list | None:
        headers = {"User-Agent": _USER_AGENT}
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                response = httpx.get(_API_URL, headers=headers, timeout=_TIMEOUT)
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as exc:
                logger.warning(
                    "RemoteOK HTTP %d (attempt %d/%d)",
                    exc.response.status_code,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except httpx.RequestError as exc:
                logger.warning(
                    "RemoteOK request error: %s (attempt %d/%d)",
                    exc,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)
        return None

    def _normalise(self, raw: dict) -> Job | None:
        try:
            return Job(
                external_id=f"remoteok_{raw['id']}",
                source="remoteok",
                title=raw["position"],
                company_name=raw.get("company", ""),
                company_domain=None,
                location=raw.get("location") or None,
                remote=True,  # RemoteOK is remote-only
                salary_min=raw.get("salary_min") or None,   # API returns 0 when absent
                salary_max=raw.get("salary_max") or None,   # API returns 0 when absent
                currency="USD" if (raw.get("salary_min") or raw.get("salary_max")) else None,
                description=raw.get("description", ""),
                apply_url=f"https://remoteok.com/l/{raw['id']}",
                url=raw.get("url", ""),
                tags=list(raw.get("tags") or []),
                posted_at=_parse_date(raw.get("date")),
                raw=raw,
            )
        except Exception:
            logger.warning(
                "Failed to normalise RemoteOK job id=%r",
                raw.get("id"),
                extra={"phase": "discovery", "action": "normalise_error"},
            )
            return None


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return None
