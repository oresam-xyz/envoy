"""
Jobspresso discovery adapter.

Fetches job listings from jobspresso.co via the WordPress REST API
(WP Job Manager plugin).  No credentials or browser required — the REST
endpoint is publicly accessible (Level 1).

REST endpoint:
    GET https://jobspresso.co/wp-json/wp/v2/job-listings
    Params: per_page=100, page=N, job-types={type_id}
    Pagination: X-WP-TotalPages response header
    Returns: JSON array of WP job-listing post objects

Tech taxonomy filters (job-types):
    5 → Engineer  (~1,250 listings)
    3 → AI & Data (~306 listings)

Key meta fields:
    _application    → apply URL (Lever, Greenhouse, direct) or bare email address
    _company_name   → company name (always populated)
    _job_location   → "United States", "Worldwide", city name, etc.
    _remote_position → 0/1 integer
    _filled         → 0/1 (skip filled listings)
    _company_website → company website URL

No salary data is present in Jobspresso listings (_job_salary fields are empty).

Enable via config:
    discovery:
      sources:
        jobspresso: true
      jobspresso:
        max_jobs: 200         # max jobs per type pass (Engineer + AI & Data)
"""

from __future__ import annotations

import html
import logging
import random
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.jobspresso")

_BASE_URL = "https://jobspresso.co"
_API_URL = f"{_BASE_URL}/wp-json/wp/v2/job-listings"
_PAGE_SIZE = 100
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_PAGE_DELAY_MIN = 0.4
_PAGE_DELAY_MAX = 1.0
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# job-types taxonomy IDs to fetch (Engineer=5, AI & Data=3)
_TECH_TYPE_IDS = [5, 3]


@register
class JobspressoAdapter(BaseDiscoveryAdapter):
    """Primary discovery adapter for jobspresso.co.

    Fetches tech listings filtered by WP Job Manager job-type taxonomy
    (Engineer + AI & Data). Results are deduplicated across type passes by
    ``external_id``.  Apply URLs may be Lever/Greenhouse links, direct company
    URLs, or bare email addresses (prefixed with ``mailto:``).
    """

    name = "jobspresso"

    def __init__(self, config: AppConfig, db: "DatabaseTracker | None" = None) -> None:
        self._config = config
        self._db = db

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        max_jobs = self._config.discovery.jobspresso.max_jobs
        seen_ids: set[str] = set()
        jobs: list[Job] = []

        type_names = {5: "Engineer", 3: "AI & Data"}
        for type_id in _TECH_TYPE_IDS:
            logger.info(
                "Jobspresso: fetching type_id=%d (%s)",
                type_id,
                type_names.get(type_id, str(type_id)),
                extra={"phase": "discovery", "action": "fetch_type"},
            )
            type_jobs = self._fetch_type(type_id, max_jobs)
            for job in type_jobs:
                if job.external_id not in seen_ids:
                    seen_ids.add(job.external_id)
                    jobs.append(job)

        logger.info(
            "Jobspresso fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _fetch_type(self, type_id: int, max_jobs: int) -> list[Job]:
        jobs: list[Job] = []
        page = 1

        while len(jobs) < max_jobs:
            params = {
                "per_page": _PAGE_SIZE,
                "page": page,
                "job-types": type_id,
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
            time.sleep(random.uniform(_PAGE_DELAY_MIN, _PAGE_DELAY_MAX))

        return jobs[:max_jobs]

    def _get_page(self, params: dict) -> tuple[list[dict] | None, int]:
        """GET one page from the REST API.  Returns (items, total_pages)."""
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "en-US,en;q=0.9",
            "Referer": _BASE_URL + "/",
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
                        "Jobspresso: HTTP %d — not retrying",
                        resp.status_code,
                        extra={"phase": "discovery", "action": "http_error_4xx"},
                    )
                    return None, 0
                logger.warning(
                    "Jobspresso: HTTP %d (attempt %d/%d)",
                    resp.status_code,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                logger.debug(
                    "Jobspresso: request error attempt %d: %s",
                    attempt,
                    exc,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)

        logger.warning(
            "Jobspresso: all retries exhausted for page %s",
            params.get("page"),
            extra={"phase": "discovery", "action": "retries_exhausted"},
        )
        return None, 0

    def _normalise(self, item: dict) -> Job | None:
        try:
            meta = item.get("meta", {})

            # Skip filled listings
            if meta.get("_filled"):
                return None

            title = html.unescape(item.get("title", {}).get("rendered", "")).strip()
            if not title:
                return None

            description = _strip_html(item.get("content", {}).get("rendered", ""))

            # Apply URL: bare email addresses get a mailto: prefix
            raw_apply = (meta.get("_application") or "").strip()
            if not raw_apply:
                apply_url = item.get("link", "")
            elif "://" not in raw_apply and "@" in raw_apply:
                apply_url = f"mailto:{raw_apply}"
            else:
                apply_url = raw_apply

            location = (meta.get("_job_location") or "").strip() or None
            remote = (
                bool(meta.get("_remote_position", 0))
                or _is_remote(location or "")
                or _is_remote(description)
            )

            return Job(
                external_id=f"jobspresso_{item['id']}",
                source="jobspresso",
                title=title,
                company_name=(meta.get("_company_name") or "").strip() or None,
                company_domain=_domain_from_url(meta.get("_company_website") or ""),
                location=location,
                remote=remote,
                salary_min=None,
                salary_max=None,
                currency=None,
                salary_period=None,
                description=description,
                apply_url=apply_url,
                url=item.get("link", apply_url),
                tags=[],
                posted_at=_parse_wp_date(item.get("date_gmt")),
                raw=item,
            )
        except Exception:
            logger.debug(
                "Jobspresso: failed to normalise item id=%s",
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
    return any(kw in lower for kw in ("remote", "work from home", "wfh", "fully remote", "worldwide", "anywhere"))


def _domain_from_url(url: str) -> str | None:
    """Extract bare domain from a website URL, e.g. 'https://stripe.com/about' → 'stripe.com'."""
    if not url:
        return None
    try:
        parsed = urlparse(url if "://" in url else f"https://{url}")
        domain = parsed.netloc.lower().lstrip("www.")
        return domain or None
    except Exception:
        return None


def _parse_wp_date(value: str | None) -> datetime | None:
    """Parse a WordPress GMT date string (ISO 8601) to a UTC datetime."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None
