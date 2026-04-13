"""
Hire Resolve SA discovery adapter.

Fetches job listings from hireresolve.co.za via the WordPress REST API
(WP Job Manager plugin).  No credentials or browser required — the REST
endpoint is publicly accessible (Level 1).

REST endpoint:
    GET https://hireresolve.co.za/wp-json/wp/v2/job-listings
    Params: per_page=100, page=N, search={term}, status=publish
    Pagination: X-WP-TotalPages response header
    Returns: JSON array of WP job-listing post objects

Key meta fields:
    _application    → apply URL (Simplify HR: hireresolve.simplify.hr/vacancy/{code})
    _company_name   → always "Hire Resolve" (recruiter, not end client)
    _job_salary     → salary string, e.g. "R300 000" or "R1 500 000"
    _job_location   → often empty; location extracted from description content
    _remote_position → 0/1 integer

ATS classification:
    hireresolve.simplify.hr → "hire_resolve"
    (classified by ats_classifier; no board token concept)

Enable via config:
    discovery:
      sources:
        hire_resolve: true
      hire_resolve:
        max_jobs: 100         # max jobs per search term
"""

from __future__ import annotations

import html
import logging
import re
import time
from datetime import datetime, timezone
from urllib.parse import quote_plus

import httpx

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.precheck import safe_key
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.hire_resolve")

_BASE_URL = "https://hireresolve.co.za"
_API_URL = f"{_BASE_URL}/wp-json/wp/v2/job-listings"
_PAGE_SIZE = 100
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# SA cities used for location extraction from job description text
_SA_CITIES = {
    "cape town", "johannesburg", "joburg", "sandton", "pretoria", "tshwane",
    "durban", "centurion", "midrand", "stellenbosch", "george", "port elizabeth",
    "gqeberha", "east london", "bloemfontein", "polokwane", "rustenburg",
    "pietermaritzburg", "nelspruit", "mbombela",
}


@register
class HireResolveAdapter(BaseDiscoveryAdapter):
    """Primary discovery adapter for hireresolve.co.za.

    Searches by keyword via the WP Job Manager REST API. Results are deduplicated
    across search terms by ``external_id``.  Apply URLs point to the Hire Resolve
    Simplify HR ATS instance (``hireresolve.simplify.hr``).
    """

    name = "hire_resolve"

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
        # Priority 2: static config (hire_resolve.search_terms → candidate.roles)
        hr_cfg = self._config.discovery.hire_resolve
        if getattr(hr_cfg, "search_terms", None):
            return list(hr_cfg.search_terms)
        candidate_roles = self._config.candidate.role_types
        if candidate_roles:
            return list(candidate_roles)
        logger.warning(
            "HireResolve: no search terms available (profile missing or empty roles) — skipping",
            extra={"phase": "discovery", "action": "fetch_skip"},
        )
        return []

    def fetch(self) -> list[Job]:
        hr_cfg = self._config.discovery.hire_resolve
        search_terms = self._get_search_terms()
        if not search_terms:
            return []

        max_jobs = hr_cfg.max_jobs
        seen_ids: set[str] = set()
        jobs: list[Job] = []

        for i, term in enumerate(search_terms, 1):
            logger.info(
                "HireResolve: searching '%s' (%d/%d)",
                term, i, len(search_terms),
                extra={"phase": "discovery", "action": "term_search"},
            )

            # Pre-check: probe total count before full fetch
            if self._db is not None:
                current_count = self._probe_count(term)
                stored_key = f"discovery.hire_resolve.{safe_key(term)}.last_count"
                stored_count = self._db.get_setting(stored_key)
                if current_count is not None and current_count == stored_count:
                    logger.info(
                        "HireResolve: '%s' count unchanged (%d) — skipping",
                        term, current_count,
                        extra={"phase": "discovery", "action": "precheck_skip"},
                    )
                    continue

            term_jobs = self._fetch_term(term, max_jobs)
            for job in term_jobs:
                if job.external_id not in seen_ids:
                    seen_ids.add(job.external_id)
                    jobs.append(job)

            # Update stored count after successful fetch
            if self._db is not None:
                current_count = self._probe_count(term)
                if current_count is not None:
                    self._db.set_setting(f"discovery.hire_resolve.{safe_key(term)}.last_count", current_count)

        logger.info(
            "HireResolve fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _probe_count(self, term: str) -> int | None:
        """Probe the total job count for a search term via a minimal API call.

        Uses per_page=1 and reads X-WP-Total header. Returns None on any error
        so callers proceed with the full fetch.
        """
        params = {
            "per_page": 1,
            "page": 1,
            "search": term,
            "status": "publish",
        }
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
        }
        try:
            resp = httpx.get(
                _API_URL,
                params=params,
                headers=headers,
                timeout=_TIMEOUT,
                follow_redirects=True,
            )
            if resp.status_code == 200:
                total_str = resp.headers.get("X-WP-Total", "")
                if total_str:
                    return int(total_str)
        except Exception as exc:
            logger.debug("HireResolve: probe failed for term=%r: %s", term, exc)
        return None

    def _fetch_term(self, term: str, max_jobs: int) -> list[Job]:
        jobs: list[Job] = []
        page = 1

        while len(jobs) < max_jobs:
            params = {
                "per_page": _PAGE_SIZE,
                "page": page,
                "search": term,
                "status": "publish",
            }
            data, total_pages = self._get_page(params)
            if data is None:
                break

            for item in data:
                job = self._normalise(item)
                if job is not None:
                    jobs.append(job)

            if page >= total_pages or not data:
                break

            page += 1
            time.sleep(0.5)

        return jobs[:max_jobs]

    def _get_page(self, params: dict) -> tuple[list[dict] | None, int]:
        """GET one page from the REST API.  Returns (items, total_pages)."""
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
        }
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                resp = httpx.get(
                    _API_URL,
                    params=params,
                    headers=headers,
                    timeout=_TIMEOUT,
                    follow_redirects=True,
                )
                if resp.status_code == 200:
                    total_pages = int(resp.headers.get("X-WP-TotalPages", "1"))
                    return resp.json(), total_pages
                if 400 <= resp.status_code < 500:
                    logger.warning(
                        "HireResolve: HTTP %d — not retrying",
                        resp.status_code,
                        extra={"phase": "discovery", "action": "http_error_4xx"},
                    )
                    return None, 0
                logger.warning(
                    "HireResolve: HTTP %d (attempt %d/%d)",
                    resp.status_code,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                logger.debug(
                    "HireResolve: request error attempt %d: %s",
                    attempt,
                    exc,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)

        logger.warning(
            "HireResolve: all retries exhausted for page %s",
            params.get("page"),
            extra={"phase": "discovery", "action": "retries_exhausted"},
        )
        return None, 0

    def _normalise(self, item: dict) -> Job | None:
        try:
            meta = item.get("meta", {})

            title = html.unescape(item.get("title", {}).get("rendered", "")).strip()
            if not title:
                return None

            description = _strip_html(item.get("content", {}).get("rendered", ""))

            # Apply URL: from _application meta (Simplify HR), fallback to job page
            apply_url = (meta.get("_application") or "").strip() or item.get("link", "")

            # Location: meta is often empty, try to extract from description
            location = (meta.get("_job_location") or "").strip() or _extract_location(description)

            # Salary: single value like "R300 000" or "R1 500 000"
            salary_min, salary_max, currency, salary_period = _parse_salary(meta.get("_job_salary") or "")

            return Job(
                external_id=f"hire_resolve_{item['id']}",
                source="hire_resolve",
                title=title,
                company_name=(meta.get("_company_name") or "Hire Resolve").strip(),
                company_domain=None,
                location=location,
                remote=bool(meta.get("_remote_position", 0)) or _is_remote(description),
                salary_min=salary_min,
                salary_max=salary_max,
                currency=currency or "ZAR",
                salary_period=salary_period,
                description=description,
                apply_url=apply_url,
                url=item.get("link", apply_url),
                tags=[],
                posted_at=_parse_wp_date(item.get("date_gmt")),
                raw=item,
            )
        except Exception:
            logger.debug(
                "HireResolve: failed to normalise item id=%s",
                item.get("id"),
                exc_info=True,
                extra={"phase": "discovery", "action": "normalise_error"},
            )
            return None


# ── Module-level helpers ───────────────────────────────────────────────────────


def _strip_html(text: str) -> str:
    """Strip HTML tags and normalise whitespace."""
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _is_remote(text: str) -> bool:
    lower = text.lower()
    return any(kw in lower for kw in ("remote", "work from home", "wfh", "fully remote"))


def _extract_location(description: str) -> str | None:
    """Best-effort extraction of SA city name from job description text."""
    lower = description.lower()
    for city in sorted(_SA_CITIES, key=len, reverse=True):  # longer first
        if city in lower:
            return city.title()
    return None


def _parse_salary(text: str) -> tuple[int | None, int | None, str | None, str | None]:
    """Parse Hire Resolve salary strings like "R300 000" or "R1 500 000".

    Returns (salary_min, salary_max, currency, period).  For single values,
    min == max.  Period markers (pm, per month, etc.) are detected from the
    text so the scorer can annualise correctly.
    """
    if not text:
        return None, None, None, None
    text_lower = text.lower()
    is_monthly = any(m in text_lower for m in (" pm", "per month", "monthly", "/month"))
    period = "monthly" if is_monthly else "annual"
    m = re.match(r"R\s*([\d\s]+)", text.strip(), re.IGNORECASE)
    if m:
        num_str = re.sub(r"\s+", "", m.group(1))
        try:
            val = int(num_str)
            return val, val, "ZAR", period
        except ValueError:
            pass
    return None, None, None, None


def _parse_wp_date(value: str | None) -> datetime | None:
    """Parse a WordPress GMT date string (ISO 8601) to a UTC datetime."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None
