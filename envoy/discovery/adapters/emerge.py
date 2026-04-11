"""
e-Merge IT Recruitment discovery adapter.

e-Merge (e-merge.co.za) is a niche South African IT recruitment agency with an
active job board (~60+ listings across tech-stack categories). WordPress site
using the WP REST API for discovery.

Bot detection: none — plain httpx works cleanly (Level 1).

Discovery uses the WP REST API (`/wp-json/wp/v2/posts`) rather than HTML
scraping. Each category is requested with `per_page=100` to minimise round
trips (vs. the old approach of one listing-page + one detail-page per job).

Pre-check optimisation: before fetching any pages, a `per_page=1` probe reads
the `X-WP-Total` response header. If the total count matches the value stored
from the previous run, the category is skipped entirely.

Categories and their WP category IDs (confirmed via /wp-json/wp/v2/categories):
  java-jobs       → 19
  cloud-jobs      → 16
  c-net-jobs      → 25
  data-jobs       → 22
  web-mobile-jobs → 18
  devops-jobs     → 21
  security-jobs   → 23
"""

from __future__ import annotations

import html
import logging
import re
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import httpx
from bs4 import BeautifulSoup

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

if TYPE_CHECKING:
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.discovery.adapters.emerge")

_BASE_URL = "https://e-merge.co.za"
_API_URL = "https://e-merge.co.za/wp-json/wp/v2/posts"
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# WP category slug (config value) → WP category ID (confirmed live)
_CAT_SLUG_TO_ID: dict[str, int] = {
    "java-jobs":       19,
    "cloud-jobs":      16,
    "c-net-jobs":      25,
    "data-jobs":       22,
    "web-mobile-jobs": 18,
    "devops-jobs":     21,
    "security-jobs":   23,
}

# Salary shorthand patterns: "R1.4M", "R720k", "Up to R1,3 million"
_SALARY_RE = re.compile(
    r"R\s*(?:up to\s*)?(\d[\d\s,\.]*)\s*(k|m|million)?",
    re.IGNORECASE,
)


@register
class EmergeAdapter(BaseDiscoveryAdapter):
    """Fetches e-merge.co.za job listings via the WordPress REST API."""

    name = "emerge"

    def __init__(self, config: AppConfig, db: "DatabaseTracker | None" = None) -> None:
        self._config = config
        self._db = db

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        emerge_cfg = self._config.discovery.emerge
        categories = emerge_cfg.categories
        max_pages = emerge_cfg.max_pages

        if not categories:
            logger.warning(
                "e-Merge: no categories configured — skipping",
                extra={"phase": "discovery", "action": "fetch_skip"},
            )
            return []

        seen_ids: set[str] = set()
        jobs: list[Job] = []

        for slug in categories:
            cat_id = _CAT_SLUG_TO_ID.get(slug)
            if cat_id is None:
                logger.warning(
                    "e-Merge: unknown category slug %r — skipping (add to _CAT_SLUG_TO_ID)",
                    slug,
                    extra={"phase": "discovery", "action": "unknown_category"},
                )
                continue

            # Pre-check: skip this category if the total post count hasn't changed
            if self._db and not self._count_changed(slug, cat_id):
                logger.debug(
                    "e-Merge: %r count unchanged — skipping",
                    slug,
                    extra={"phase": "discovery", "action": "precheck_skip"},
                )
                continue

            page_jobs, new_total = self._fetch_category(slug, cat_id, max_pages)
            for job in page_jobs:
                if job.external_id not in seen_ids:
                    seen_ids.add(job.external_id)
                    jobs.append(job)

            # Persist new count so the next run can skip if unchanged
            if self._db and new_total is not None:
                self._db.set_setting(f"discovery.emerge.count.{slug}", new_total)

        logger.info(
            "e-Merge fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ── Pre-check ────────────────────────────────────────────────────────────

    def _count_changed(self, slug: str, cat_id: int) -> bool:
        """Return True if the total post count for this category has changed.

        Fires a cheap per_page=1 probe and reads the X-WP-Total header.
        Returns True (i.e. "fetch needed") on probe failure so we never skip
        a category due to a transient network error.
        """
        _, _, total = self._get_page({"categories": cat_id, "per_page": 1, "page": 1})
        if total is None:
            return True  # probe failed — proceed with full fetch
        stored = self._db.get_setting(f"discovery.emerge.count.{slug}")  # type: ignore[union-attr]
        return stored != total

    # ── Fetch ─────────────────────────────────────────────────────────────────

    def _fetch_category(
        self, slug: str, cat_id: int, max_pages: int
    ) -> tuple[list[Job], int | None]:
        """Paginate the REST API for one category. Returns (jobs, final_total_count)."""
        jobs: list[Job] = []
        page = 1
        last_total: int | None = None

        while page <= max_pages:
            params: dict[str, Any] = {
                "categories": cat_id,
                "per_page": 100,
                "page": page,
                "orderby": "date",
                "order": "desc",
                "status": "publish",
            }
            posts, total_pages, total_count = self._get_page(params)
            if posts is None:
                break
            last_total = total_count
            for post in posts:
                job = self._normalise(post, slug)
                if job:
                    jobs.append(job)
            if page >= total_pages:
                break
            page += 1

        return jobs, last_total

    # ── HTTP helper ───────────────────────────────────────────────────────────

    def _get_page(
        self, params: dict
    ) -> tuple[list[dict] | None, int, int | None]:
        """Fetch one page from the WP REST API.

        Returns: (posts_or_None, total_pages, total_count_or_None)
        """
        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "application/json",
            "Referer": _BASE_URL,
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
                if resp.status_code == 400:
                    # Out-of-range page — normal end of pagination
                    return None, 0, None
                if 400 <= resp.status_code < 500:
                    logger.warning(
                        "e-Merge REST API HTTP %d (no retry): params=%s",
                        resp.status_code,
                        params,
                        extra={"phase": "discovery", "action": "http_error"},
                    )
                    return None, 0, None
                resp.raise_for_status()

                total_pages = int(resp.headers.get("X-WP-TotalPages", "1"))
                total_count_str = resp.headers.get("X-WP-Total")
                total_count = int(total_count_str) if total_count_str else None
                return resp.json(), total_pages, total_count

            except httpx.HTTPStatusError as exc:
                logger.warning(
                    "e-Merge REST API HTTP %d (attempt %d/%d)",
                    exc.response.status_code,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except httpx.RequestError as exc:
                logger.warning(
                    "e-Merge REST API request error: %s (attempt %d/%d)",
                    exc,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)

        return None, 0, None

    # ── Normalisation ─────────────────────────────────────────────────────────

    def _normalise(self, post: dict, category_slug: str) -> Job | None:
        """Map a WP REST post dict to a Job."""
        post_id = str(post.get("id", "")).strip()
        if not post_id:
            return None

        title = html.unescape(
            post.get("title", {}).get("rendered", "")
        ).strip()
        if not title:
            return None

        content_html = post.get("content", {}).get("rendered", "")
        description = BeautifulSoup(
            content_html, "html.parser"
        ).get_text(separator=" ", strip=True)
        if not description:
            logger.warning(
                "e-Merge: empty description for post_id=%s — skipping",
                post_id,
                extra={"phase": "discovery", "action": "empty_description"},
            )
            return None

        posted_at = _parse_wp_date(post.get("date_gmt"))
        apply_url = post.get("link", "")
        salary_min, salary_max = _extract_salary(title + " " + description)
        location = _extract_location(description)
        remote = _is_remote(description, location)
        company_name = _extract_company(description)

        return Job(
            external_id=f"emerge_{post_id}",
            source="emerge",
            title=title,
            company_name=company_name or "",
            company_domain=None,
            location=location or "South Africa",
            remote=remote,
            salary_min=salary_min,
            salary_max=salary_max,
            currency="ZAR" if (salary_min or salary_max) else None,
            description=description,
            apply_url=apply_url,
            url=apply_url,
            tags=[category_slug],
            posted_at=posted_at,
            raw={"post_id": post_id, "category": category_slug},
        )


# ── Shared utilities ───────────────────────────────────────────────────────────


def _parse_wp_date(value: str | None) -> datetime | None:
    """ISO 8601 string from WP date_gmt field → UTC datetime."""
    if not value:
        return None
    try:
        return datetime.fromisoformat(value).replace(tzinfo=timezone.utc)
    except (ValueError, TypeError):
        return None


def _extract_salary(text: str) -> tuple[int | None, int | None]:
    """Parse salary figures from title + description text.

    Handles shorthand: R720k → 720000, R1.4M / R1.4 million → 1400000.
    Returns (salary_min, salary_max).
    """
    matches = _SALARY_RE.findall(text)
    values: list[int] = []
    for raw_num, suffix in matches:
        cleaned = raw_num.replace(" ", "").replace(",", ".")
        try:
            num = float(cleaned)
        except ValueError:
            continue
        suffix_lower = suffix.lower()
        if suffix_lower == "k":
            num *= 1_000
        elif suffix_lower in ("m", "million"):
            num *= 1_000_000
        values.append(int(num))

    if len(values) >= 2:
        return min(values), max(values)
    if len(values) == 1:
        return values[0], None
    return None, None


def _extract_location(description: str) -> str | None:
    """Heuristic: look for SA city names in the description."""
    sa_cities = re.compile(
        r"\b(Cape Town|Johannesburg|Sandton|Pretoria|Durban|Midrand|Centurion|"
        r"Stellenbosch|Port Elizabeth|Gqeberha|East London|Bloemfontein|"
        r"Hybrid|Remote)\b",
        re.IGNORECASE,
    )
    m = sa_cities.search(description)
    if m is None:
        return None
    return m.group(1).title()


def _is_remote(description: str, location: str | None) -> bool:
    combined = description.lower()
    if location:
        combined += " " + location.lower()
    return "remote" in combined or "work from home" in combined or "wfh" in combined


def _extract_company(description: str) -> str | None:
    """Try to extract the actual client company name from the listing."""
    m = re.search(
        r"(?:client\s*[:\-–]\s*|our client[,\s]+)([A-Z][^,\n\r.]{2,60})",
        description,
        re.IGNORECASE,
    )
    if m:
        candidate = m.group(1).strip().rstrip(",.")
        if len(candidate.split()) <= 5:
            return candidate
    return None
