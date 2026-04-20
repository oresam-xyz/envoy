"""
PNet discovery adapter.

PNet (pnet.co.za) is South Africa's largest general-purpose job board,
powered by Stepstone. No JSON API is available — all data is scraped from
server-rendered HTML using stable ``data-at`` / ``data-testid`` attributes
from Stepstone's Genesis design system.

Discovery is a two-step process:
  1. Fetch search results HTML to collect job detail URLs (25 per page).
  2. Fetch each job detail page and extract the embedded LD+JSON JobPosting
     schema, which contains the full description, employment type, and an
     exact ``datePosted`` timestamp.

Bot difficulty: Level 2 — plain httpx with browser-like headers required.
Confirmed cookieless fetch returns HTTP 200 with full HTML when using a
realistic Chrome UA + Sec-Fetch-* headers (403 with bot UA, 2026-04-17).

Key findings from live browser research (2026-04-06):
  Search URL:    https://www.pnet.co.za/jobs/{keyword}?page=N[&ag={age}]
  Age filters:   ag=age_1 (≤24 h), ag=age_7 (≤7 days)
  Job detail URL: /jobs--{slug}--{id}-inline.html  (id is a numeric string)
  Stable selectors:
    data-at="job-item-title"         → <a> with href + title text
    data-at="job-item-company-name"  → company name <span>
    data-at="job-item-location"      → location <span>
    <time datetime="…">              → ISO 8601 posting date (used only as
                                       fallback; LD+JSON is preferred)
  LD+JSON JobPosting on detail page:
    title, hiringOrganization.name, jobLocation.address,
    datePosted, employmentType, directApply, description (HTML ~3 k chars)

PNet native apply ("I'm interested") requires a logged-in PNet account with
a saved CV and is not automatable without credentials. apply_url is set to
the job detail page URL; ats_type="pnet" marks the listing as currently
unapplicable via automation.
"""

from __future__ import annotations

import json
import logging
import random
import re
import time
from datetime import datetime, timedelta, timezone
from html import unescape

import httpx
from bs4 import BeautifulSoup

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.precheck import safe_key
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.pnet")

_BASE_URL = "https://www.pnet.co.za"
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_PAGE_SIZE = 25          # PNet search results page size (fixed by platform)
_DETAIL_DELAY_MIN = 0.3  # seconds between detail page requests (polite crawling)
_DETAIL_DELAY_MAX = 0.9
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_ID_RE = re.compile(r"--(\d+)-inline\.html")
_EXTERNAL_ID_RE = re.compile(r'"externalId"\s*:\s*"([0-9a-f-]{36})"')
_EASY_APPLY_RE = re.compile(r'"badges"\s*:\s*\[[^\]]*"Easy apply"', re.IGNORECASE)

@register
class PNetAdapter(BaseDiscoveryAdapter):
    name = "pnet"

    def __init__(self, config: AppConfig, db: "DatabaseTracker | None" = None) -> None:
        self._config = config
        self._db = db

    def requires_credentials(self) -> bool:
        return False

    def _get_search_terms(self) -> list[str]:
        # Priority 1: live profile roles from DB
        if self._db is not None:
            from envoy.candidate.profile import load_profile
            profile = load_profile(self._db)
            if profile and profile.roles:
                return list(profile.roles)
        # Priority 2: static config (pnet.search_terms → candidate.roles)
        pnet_terms = self._config.discovery.pnet.search_terms
        if pnet_terms:
            return list(pnet_terms)
        candidate_roles = self._config.candidate.role_types
        if candidate_roles:
            return list(candidate_roles)
        logger.warning(
            "PNet: no search terms available (profile missing or empty roles) — skipping",
            extra={"phase": "discovery", "action": "fetch_skip"},
        )
        return []

    def fetch(self) -> list[Job]:
        if self._is_blocked():
            return []

        pnet_cfg = self._config.discovery.pnet
        search_terms = self._get_search_terms()
        if not search_terms:
            return []

        results_wanted = pnet_cfg.results_wanted
        hours_old = pnet_cfg.hours_old

        # Dynamic hours_old: use elapsed time since last run if shorter than configured value
        if self._db is not None:
            last_run_str = self._db.get_setting("discovery.pnet.last_run_at")
            if last_run_str:
                try:
                    last_run = datetime.fromisoformat(last_run_str)
                    elapsed_hours = (datetime.now(timezone.utc) - last_run).total_seconds() / 3600
                    hours_old = min(elapsed_hours, hours_old)
                except Exception:
                    pass
            # Record the start of this run before any fetching
            self._db.set_setting("discovery.pnet.last_run_at", datetime.now(timezone.utc).isoformat())

        age_filter = _hours_to_age_filter(int(hours_old))
        cutoff = datetime.now(timezone.utc) - timedelta(hours=hours_old)

        seen_ids: set[str] = set()
        jobs: list[Job] = []

        logger.debug(
            "PNet fetch starting: terms=%r results_wanted=%d hours_old=%.1f age_filter=%r",
            search_terms,
            results_wanted,
            hours_old,
            age_filter,
            extra={"phase": "discovery", "action": "fetch_start"},
        )

        for i, term in enumerate(search_terms, 1):
            if len(jobs) >= results_wanted:
                break
            if self._blocked_this_run:
                break

            logger.info(
                "PNet: searching '%s' (%d/%d)",
                term, i, len(search_terms),
                extra={"phase": "discovery", "action": "term_search"},
            )
            keyword_slug = _to_keyword_slug(term)

            # Pre-check: probe first ID + page count before fetching detail pages
            if self._db is not None:
                first_id, page_count = self._probe_term(keyword_slug, age_filter)
                stored_first_key = f"discovery.pnet.{safe_key(term)}.last_first_id"
                stored_page_key = f"discovery.pnet.{safe_key(term)}.last_page_count"
                stored_first = self._db.get_setting(stored_first_key)
                stored_pages = self._db.get_setting(stored_page_key)
                if (
                    first_id is not None and first_id == stored_first
                    and page_count is not None and page_count == stored_pages
                ):
                    logger.info(
                        "PNet: '%s' unchanged (first_id=%s, pages=%d) — skipping",
                        term, first_id, page_count,
                        extra={"phase": "discovery", "action": "precheck_skip"},
                    )
                    continue

            listing_urls = self._collect_listing_urls(
                keyword_slug, age_filter, results_wanted - len(jobs)
            )

            # State update: capture first_id and page_count from the collected results
            if self._db is not None and listing_urls:
                new_first_id = _extract_id(listing_urls[0])
                if new_first_id:
                    self._db.set_setting(f"discovery.pnet.{safe_key(term)}.last_first_id", new_first_id)
                # Re-probe to get accurate page count after fetch
                _, new_page_count = self._probe_term(keyword_slug, age_filter)
                if new_page_count is not None:
                    self._db.set_setting(f"discovery.pnet.{safe_key(term)}.last_page_count", new_page_count)

            for url in listing_urls:
                if len(jobs) >= results_wanted:
                    break

                job_id = _extract_id(url)
                if not job_id:
                    continue
                ext_id = f"pnet_{job_id}"
                if ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)

                job = self._fetch_detail(url, job_id)
                if job is None:
                    continue
                # Post-filter by exact posting date from LD+JSON
                if job.posted_at and job.posted_at < cutoff:
                    continue
                jobs.append(job)

        logger.info(
            "PNet fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )

        if self._blocked_this_run:
            self._record_failed_run()
        elif jobs:
            self._clear_block_counter()

        return jobs

    # ── Pre-check ──────────────────────────────────────────────────────────────

    def _probe_term(
        self, keyword_slug: str, age_filter: str | None
    ) -> tuple[str | None, int | None]:
        """Probe page 1 of a search to get the first job ID and total page count.

        Returns (first_id, page_count). Either may be None on failure — caller
        proceeds with the full fetch if either value is missing.
        """
        params: dict[str, object] = {"page": 1}
        if age_filter:
            params["ag"] = age_filter
        html = self._get_html(f"/jobs/{keyword_slug}", params)
        if html is None:
            return None, None
        try:
            soup = BeautifulSoup(html, "html.parser")
            first_link = soup.find("a", attrs={"data-at": "job-item-title"})
            first_id: str | None = None
            if first_link:
                href = first_link.get("href", "")
                if href and href.endswith("-inline.html"):
                    first_id = _extract_id(_BASE_URL + href)
            page_text = soup.get_text()
            page_count: int | None = None
            page_match = re.search(r"Page\s+(\d+)\s+of\s+(\d+)", page_text)
            if page_match:
                page_count = int(page_match.group(2))
            else:
                page_count = 1  # single-page result set
            return first_id, page_count
        except Exception as exc:
            logger.debug("PNet: probe failed for slug=%r: %s", keyword_slug, exc)
            return None, None

    # ── Collect listing URLs from search results pages ─────────────────────────

    def _collect_listing_urls(
        self,
        keyword_slug: str,
        age_filter: str | None,
        max_count: int,
    ) -> list[str]:
        """Scrape search results pages to collect job detail URLs."""
        urls: list[str] = []
        page = 1

        while len(urls) < max_count:
            params: dict[str, object] = {"page": page}
            if age_filter:
                params["ag"] = age_filter

            html = self._get_html(f"/jobs/{keyword_slug}", params)
            if html is None:
                break

            soup = BeautifulSoup(html, "html.parser")
            page_links = soup.find_all("a", attrs={"data-at": "job-item-title"})
            page_urls = [
                _BASE_URL + a["href"]
                for a in page_links
                if a.get("href", "").endswith("-inline.html")
            ]
            if not page_urls:
                break

            urls.extend(page_urls)

            # Determine total page count from embedded text "Page N of M"
            page_text = soup.get_text()
            page_match = re.search(r"Page\s+(\d+)\s+of\s+(\d+)", page_text)
            if not page_match or page >= int(page_match.group(2)):
                break
            page += 1

        return urls[:max_count]

    # ── Fetch and parse a single job detail page ───────────────────────────────

    def _fetch_detail(self, url: str, job_id: str) -> Job | None:
        time.sleep(random.uniform(_DETAIL_DELAY_MIN, _DETAIL_DELAY_MAX))
        html = self._get_html_abs(url)
        if html is None:
            return None
        return _parse_detail(html, url, job_id)

    # ── HTTP helpers ───────────────────────────────────────────────────────────

    def _get_html(self, path: str, params: dict | None = None) -> str | None:
        result = self._get_html_abs(f"{_BASE_URL}{path}", params)
        if result is None and self._last_status == 403:
            self._signal_http_block()
        return result

    def _get_html_abs(self, url: str, params: dict | None = None) -> str | None:
        self._last_status: int | None = None
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8",
            "Accept-Language": "en-ZA,en;q=0.9,en-US;q=0.8",
            "Accept-Encoding": "gzip, deflate, br",
            "Sec-Fetch-Dest": "document",
            "Sec-Fetch-Mode": "navigate",
            "Sec-Fetch-Site": "none",
            "Sec-Fetch-User": "?1",
            "Upgrade-Insecure-Requests": "1",
        }
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                response = httpx.get(
                    url,
                    params=params,
                    headers=headers,
                    timeout=_TIMEOUT,
                    follow_redirects=True,
                )
                response.raise_for_status()
                return response.text
            except httpx.HTTPStatusError as exc:
                self._last_status = exc.response.status_code
                logger.warning(
                    "PNet HTTP %d (attempt %d/%d) url=%r",
                    exc.response.status_code,
                    attempt,
                    _MAX_RETRIES,
                    url,
                    extra={"phase": "discovery", "action": "http_error"},
                )
                if exc.response.status_code in (403, 404, 410):
                    break  # blocked or gone — no point retrying
                if exc.response.status_code == 429:
                    break  # rate-limited — stop retrying this URL
            except httpx.RequestError as exc:
                logger.warning(
                    "PNet request error: %s (attempt %d/%d)",
                    exc,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)
        return None


# ── Parsing helpers (module-level for testability) ─────────────────────────────


def _parse_detail(html: str, url: str, job_id: str) -> Job | None:
    """Parse a job detail page HTML and return a Job, or None on failure."""
    try:
        soup = BeautifulSoup(html, "html.parser")
        ld = _extract_ld_json(soup)
        if ld is None:
            logger.warning(
                "PNet: no LD+JSON JobPosting found for job %s",
                job_id,
                extra={"phase": "discovery", "action": "parse_error"},
            )
            return None

        description = _strip_html(ld.get("description", ""))
        company = (ld.get("hiringOrganization") or {}).get("name", "")
        address = ((ld.get("jobLocation") or {}).get("address") or {})
        location = _build_location(address)
        employment_type = ld.get("employmentType", "") or ""
        remote = "REMOTE" in employment_type.upper()

        # Extract UUID and detect Easy Apply from server-rendered __PRELOADED_STATE__
        m = _EXTERNAL_ID_RE.search(html)
        external_id_uuid = m.group(1) if m else None
        is_easy_apply = bool(_EASY_APPLY_RE.search(html))

        if is_easy_apply and external_id_uuid:
            apply_url_to_use = (
                f"https://www.pnet.co.za/job/{external_id_uuid}"
                f"/application/dynamic-apply?workflow=ApplyExpress&locale=en_ZA"
            )
        else:
            apply_url_to_use = url  # job detail page; ats_type=pnet, unapplicable

        raw: dict = {"ld_json": ld, "url": url}
        if external_id_uuid:
            raw["pnet_external_id"] = external_id_uuid

        return Job(
            external_id=f"pnet_{job_id}",
            source="pnet",
            title=(ld.get("title") or "").strip(),
            company_name=company,
            company_domain=None,
            location=location,
            remote=remote,
            salary_min=None,
            salary_max=None,
            currency=None,
            description=description,
            apply_url=apply_url_to_use,
            url=url,
            tags=[],
            posted_at=_parse_date(ld.get("datePosted")),
            raw=raw,
        )
    except Exception:
        logger.warning(
            "PNet: failed to parse detail for job %s",
            job_id,
            extra={"phase": "discovery", "action": "parse_error"},
            exc_info=True,
        )
        return None


def _extract_ld_json(soup: BeautifulSoup) -> dict | None:
    """Return the first JobPosting LD+JSON block from the page, or None."""
    for tag in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(tag.string or "")
            if isinstance(data, dict) and data.get("@type") == "JobPosting":
                return data
        except (json.JSONDecodeError, AttributeError):
            continue
    return None


def _strip_html(html: str) -> str:
    """Convert an HTML description to plain text."""
    if not html:
        return ""
    text = BeautifulSoup(html, "html.parser").get_text(separator="\n")
    text = unescape(text)
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _build_location(address: dict) -> str | None:
    city = address.get("addressLocality", "") or ""
    region = address.get("addressRegion", "") or ""
    country = address.get("addressCountry", "") or ""
    parts = [p for p in (city, region, country) if p]
    return ", ".join(parts) if parts else None


def _to_keyword_slug(term: str) -> str:
    """Convert a search term to PNet's URL slug (lowercase, hyphenated).

    Examples:
        "Software Engineer" → "software-engineer"
        "Python Developer"  → "python-developer"
    """
    return re.sub(r"[^a-z0-9]+", "-", term.strip().lower()).strip("-")


def _hours_to_age_filter(hours: int) -> str | None:
    """Map an hours_old value to PNet's ``ag`` query parameter.

    PNet supports coarse date filters:
      age_1  → new jobs (approx. last 24 h)
      age_7  → last 7 days

    Returns None (no filter) for larger windows; results are post-filtered
    precisely by the ``datePosted`` field in the LD+JSON.
    """
    if hours <= 24:
        return "age_1"
    if hours <= 168:
        return "age_7"
    return None


def _extract_id(url: str) -> str | None:
    m = _ID_RE.search(url)
    return m.group(1) if m else None


def _parse_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return dt.astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return None
