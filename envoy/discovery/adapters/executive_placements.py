"""
Executive Placements discovery adapter.

Scrapes job listings from executiveplacements.com — South Africa's largest
recruiter-facing job board (~7,880 active listings, 2.5M monthly visitors).

No public API or RSS feed exists; the adapter uses plain httpx POST requests
against the same HTML endpoints the browser uses.  Bot level 1 — no JavaScript
execution, CAPTCHA, or session required for discovery.

Feed endpoint:
    POST https://www.executiveplacements.com/jobList.asp
    Params: kwds, city, candidateCategory, start (pagination by 10)
    Returns: HTML page with div.entry job cards

Description endpoint:
    POST https://www.executiveplacements.com/getJobDescription.php
    Params: jobID, kwds
    Returns: HTML fragment (strip tags to get plain text)

Apply URL format (used for ATS classification):
    https://www.executiveplacements.com/cvs.asp?jobID={jobID}

Enable via config:
    discovery:
      sources:
        executive_placements: true
      executive_placements:
        location: ""          # e.g. "Cape Town" — empty = no filter
        max_pages: 5          # 10 results/page × 5 pages = 50 jobs per term
"""

from __future__ import annotations

import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone

import httpx
from bs4 import BeautifulSoup, NavigableString

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.precheck import safe_key
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.executive_placements")

_BASE_URL = "https://www.executiveplacements.com"
_LIST_URL = f"{_BASE_URL}/jobList.asp"
_DESC_URL = f"{_BASE_URL}/getJobDescription.php"
_PAGE_SIZE = 10
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_DESC_MIN_LENGTH = 200  # fallback to snippet if description is shorter than this


@register
class ExecutivePlacementsAdapter(BaseDiscoveryAdapter):
    """Primary discovery adapter for executiveplacements.com.

    Searches by keyword × location combinations, paginates through results,
    and fetches full job descriptions from the AJAX endpoint.
    """

    name = "executive_placements"

    def __init__(self, config: AppConfig, db: "DatabaseTracker | None" = None) -> None:
        self._config = config
        self._db = db

    def requires_credentials(self) -> bool:
        return False

    def _get_search_terms(self) -> list[str]:
        if self._db is not None:
            from envoy.candidate.profile import load_profile
            profile = load_profile(self._db)
            if profile and profile.roles:
                return list(profile.roles)
        # Fallback: static config search_terms → candidate.role_types
        ep_terms = self._config.discovery.executive_placements.search_terms
        if ep_terms:
            return list(ep_terms)
        candidate_roles = self._config.candidate.role_types
        if candidate_roles:
            return list(candidate_roles)
        logger.warning(
            "ExecutivePlacements: no search terms available (profile missing or empty roles) — skipping",
            extra={"phase": "discovery", "action": "fetch_skip"},
        )
        return []

    def fetch(self) -> list[Job]:
        ep_cfg = self._config.discovery.executive_placements
        search_terms = self._get_search_terms()
        if not search_terms:
            return []

        if ep_cfg.location:
            locations: list[str] = [ep_cfg.location]
        elif self._config.candidate.locations:
            locations = list(self._config.candidate.locations)
        else:
            locations = [""]  # no location filter

        max_pages = ep_cfg.max_pages
        seen_ids: set[str] = set()
        jobs: list[Job] = []

        for i, term in enumerate(search_terms, 1):
            logger.info(
                "ExecutivePlacements: searching '%s' (%d/%d)",
                term, i, len(search_terms),
                extra={"phase": "discovery", "action": "term_search"},
            )

            # Pre-check: probe the first job ID before fetching descriptions
            if self._db is not None:
                current_first_id = self._probe_first_id(term)
                stored_key = f"discovery.executive_placements.{safe_key(term)}.last_first_id"
                stored_first_id = self._db.get_setting(stored_key)
                if current_first_id is not None and current_first_id == stored_first_id:
                    logger.info(
                        "ExecutivePlacements: '%s' first_id unchanged (%s) — skipping",
                        term, current_first_id,
                        extra={"phase": "discovery", "action": "precheck_skip"},
                    )
                    continue

            for location in locations:
                term_jobs = self._fetch_term(term, location, max_pages)
                for job in term_jobs:
                    if job.external_id not in seen_ids:
                        seen_ids.add(job.external_id)
                        jobs.append(job)
                time.sleep(random.uniform(1.0, 2.5))

            # State update: re-probe after fetch to capture current first ID
            if self._db is not None:
                updated_first_id = self._probe_first_id(term)
                if updated_first_id:
                    self._db.set_setting(
                        f"discovery.executive_placements.{safe_key(term)}.last_first_id",
                        updated_first_id,
                    )

        logger.info(
            "ExecutivePlacements fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _probe_first_id(self, term: str) -> str | None:
        """Return the first job ID from the listing page for change detection.

        Uses no location filter (empty city) to ensure a consistent result.
        Returns None on any error so the caller proceeds with the full fetch.
        """
        payload = {"kwds": term, "city": "", "candidateCategory": "", "start": "0"}
        html = self._post_with_retry(_LIST_URL, data=payload)
        if html is None:
            return None
        try:
            entries = self._parse_listing_html(html, term)
            if entries:
                return entries[0]["job_id"]
        except Exception as exc:
            logger.debug("ExecutivePlacements: probe failed for term=%r: %s", term, exc)
        return None

    def _fetch_term(self, term: str, location: str, max_pages: int) -> list[Job]:
        jobs: list[Job] = []
        for page in range(max_pages):
            start = page * _PAGE_SIZE
            entries = self._fetch_listing_page(term, location, start)
            if not entries:
                break
            for entry in entries:
                job = self._enrich_and_normalise(entry)
                if job is not None:
                    jobs.append(job)
            if len(entries) < _PAGE_SIZE:
                break  # partial page = last page
            time.sleep(random.uniform(0.5, 1.5))
        return jobs

    def _fetch_listing_page(self, term: str, location: str, start: int) -> list[dict]:
        payload = {
            "kwds": term,
            "city": location,
            "candidateCategory": "",
            "start": str(start),
        }
        html = self._post_with_retry(_LIST_URL, data=payload)
        if html is None:
            return []
        return self._parse_listing_html(html, term)

    def _parse_listing_html(self, html: str, kwds: str) -> list[dict]:
        soup = BeautifulSoup(html, "html.parser")
        entries = []
        for div in soup.select("div.entry"):
            try:
                # BeautifulSoup lowercases attribute names — use "data-jobid"
                heart = div.find(attrs={"data-jobid": True})
                if not heart:
                    continue
                job_id = str(heart["data-jobid"]).strip()
                if not job_id:
                    continue

                # Title: <strong> tag (previously <h2>)
                strong = div.find("strong")
                if not strong:
                    continue
                title = strong.get_text(strip=True)
                if not title:
                    continue

                # Detail URL: first anchor whose href contains "/Jobs/"
                detail_anchor = div.find("a", href=lambda h: h and "/Jobs/" in h)
                detail_url: str | None = None
                if detail_anchor:
                    href = detail_anchor.get("href", "")
                    detail_url = (_BASE_URL + href) if href.startswith("/") else href or None

                # Location: first non-empty text node after the <strong> tag
                location_text: str | None = None
                found_strong = False
                for child in div.children:
                    if child is strong:
                        found_strong = True
                        continue
                    if found_strong and isinstance(child, NavigableString):
                        text = child.strip()
                        if text and text != "-":
                            location_text = text
                            break

                # Date: <span> with inline color style (e.g. "2 days ago")
                date_span = div.find("span", style=lambda s: s and "color" in s)
                date_raw = date_span.get_text(strip=True) if date_span else None

                # Extract snippet from first non-empty <p> tag as fallback
                snippet = ""
                for p in div.find_all("p"):
                    text = p.get_text(strip=True)
                    if text:
                        snippet = text
                        break

                entries.append(
                    {
                        "job_id": job_id,
                        "title": title,
                        "location": location_text,
                        "date_raw": date_raw,
                        "snippet": snippet,
                        "detail_url": detail_url,
                        "apply_url": f"{_BASE_URL}/cvs.asp?jobID={job_id}",
                        "kwds": kwds,
                    }
                )
            except Exception:
                logger.debug(
                    "ExecutivePlacements: failed to parse .entry div",
                    exc_info=True,
                    extra={"phase": "discovery", "action": "parse_error"},
                )
        return entries

    def _enrich_and_normalise(self, entry: dict) -> Job | None:
        job_id = entry["job_id"]
        description = self._fetch_description(job_id, entry.get("kwds", ""))
        if not description or len(description) < _DESC_MIN_LENGTH:
            description = entry.get("snippet") or description or ""

        try:
            return Job(
                external_id=f"ep_{job_id}",
                source="executive_placements",
                title=entry["title"],
                company_name="EP Recruiter",  # recruiter name; only on detail page
                company_domain=None,
                location=entry.get("location"),
                remote=_is_remote(
                    (entry.get("location") or "") + " " + entry["title"]
                ),
                salary_min=None,
                salary_max=None,
                currency="ZAR",
                description=description,
                apply_url=entry["apply_url"],
                url=entry.get("detail_url") or entry["apply_url"],
                tags=[],
                posted_at=_parse_relative_date(entry.get("date_raw")),
                raw=entry,
            )
        except Exception:
            logger.debug(
                "ExecutivePlacements: failed to normalise job_id=%s",
                job_id,
                exc_info=True,
                extra={"phase": "discovery", "action": "normalise_error"},
            )
            return None

    def _fetch_description(self, job_id: str, kwds: str) -> str | None:
        payload = {"jobID": job_id, "kwds": kwds}
        html = self._post_with_retry(_DESC_URL, data=payload)
        if not html:
            return None
        return _strip_html(html) or None

    def _post_with_retry(self, url: str, data: dict) -> str | None:
        headers = {
            "User-Agent": _USER_AGENT,
            "Content-Type": "application/x-www-form-urlencoded",
            "Referer": _BASE_URL,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                resp = httpx.post(
                    url,
                    data=data,
                    headers=headers,
                    timeout=_TIMEOUT,
                    follow_redirects=True,
                )
                if resp.status_code == 200:
                    return resp.text
                if 400 <= resp.status_code < 500:
                    logger.warning(
                        "ExecutivePlacements: HTTP %d for %s — not retrying",
                        resp.status_code,
                        url,
                        extra={"phase": "discovery", "action": "http_error_4xx"},
                    )
                    return None
                logger.warning(
                    "ExecutivePlacements: HTTP %d for %s (attempt %d/%d)",
                    resp.status_code,
                    url,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                logger.debug(
                    "ExecutivePlacements: request error attempt %d: %s",
                    attempt,
                    exc,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)
        logger.warning(
            "ExecutivePlacements: all retries exhausted for %s",
            url,
            extra={"phase": "discovery", "action": "retries_exhausted"},
        )
        return None


# ── Module-level helpers ───────────────────────────────────────────────────────


def _strip_html(text: str) -> str:
    """Strip HTML tags and normalise whitespace."""
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _is_remote(text: str) -> bool:
    lower = text.lower()
    return any(kw in lower for kw in ("remote", "work from home", "wfh", "fully remote"))


def _parse_relative_date(value: str | None) -> datetime | None:
    """Convert EP's relative date strings to UTC datetimes.

    Handles: "today", "yesterday", "N days ago", "N weeks ago", "N months ago".
    Returns None for unrecognised formats.
    """
    if not value:
        return None
    lower = value.lower().strip()
    now = datetime.now(timezone.utc)

    if lower in ("today", "just now"):
        return now
    if lower == "yesterday":
        return now - timedelta(days=1)

    m = re.match(r"(\d+)\s+(day|days|week|weeks|month|months)\s+ago", lower)
    if m:
        n = int(m.group(1))
        unit = m.group(2).rstrip("s")
        if unit == "day":
            return now - timedelta(days=n)
        if unit == "week":
            return now - timedelta(weeks=n)
        if unit == "month":
            return now - timedelta(days=n * 30)

    return None
