"""
e-Merge IT Recruitment discovery adapter.

e-Merge (e-merge.co.za) is a niche South African IT recruitment agency with an
active job board (~60+ listings across tech-stack categories). WordPress site
with category-paginated listings and Contact Form 7 (CF7) apply forms.

Bot detection: none — plain httpx works cleanly (Level 1).

Discovery is category-based (not keyword-driven) since the site organises
listings by tech domain:
  - /java-jobs/
  - /cloud-jobs/
  - /c-net-jobs/
  - /data-jobs/
  - /web-mobile-jobs/
  - /devops-jobs/
  - /security-jobs/

Each category page lists ~12 jobs. Subsequent pages are served at:
  /{category}/2/, /{category}/3/, …

Job detail pages embed a Contact Form 7 form with a hidden
`_wpcf7_container_post` field — the WordPress post ID — used as the
canonical external ID: `emerge_{post_id}`.

Apply URL: the job detail page itself (CF7 form lives there).
Company: the actual client name if visible in the listing; `None` otherwise
         (e-Merge is the recruiter, not the employer).
"""

from __future__ import annotations

import logging
import random
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup

from envoy.config import AppConfig
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.emerge")

_BASE_URL = "https://e-merge.co.za"
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

_DETAIL_DELAY_MIN = 0.5
_DETAIL_DELAY_MAX = 1.5
_PAGE_DELAY_MIN = 1.5
_PAGE_DELAY_MAX = 3.5

# Salary shorthand patterns: "R1.4M", "R720k", "Up to R1,3 million"
_SALARY_RE = re.compile(
    r"R\s*(?:up to\s*)?(\d[\d\s,\.]*)\s*(k|m|million)?",
    re.IGNORECASE,
)


@register
class EmergeAdapter(BaseDiscoveryAdapter):
    """Scrapes e-merge.co.za for IT job listings."""

    name = "emerge"

    def __init__(self, config: AppConfig) -> None:
        self._config = config

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        emerge_cfg = self._config.discovery.emerge

        categories = emerge_cfg.categories
        if not categories:
            logger.warning(
                "e-Merge: no categories configured — skipping",
                extra={"phase": "discovery", "action": "fetch_skip"},
            )
            return []

        max_pages = emerge_cfg.max_pages
        seen_ids: set[str] = set()
        jobs: list[Job] = []

        for category in categories:
            detail_urls = self._scrape_category_pages(category, max_pages)
            for url in detail_urls:
                time.sleep(random.uniform(_DETAIL_DELAY_MIN, _DETAIL_DELAY_MAX))
                job = self._fetch_detail(url, category)
                if job is None:
                    continue
                if job.external_id in seen_ids:
                    continue
                seen_ids.add(job.external_id)
                jobs.append(job)

        logger.info(
            "e-Merge fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ── Category page scraping ───────────────────────────────────────────────

    def _scrape_category_pages(self, category: str, max_pages: int) -> list[str]:
        """Return detail-page URLs from all paginated listing pages for a category."""
        urls: list[str] = []

        for page_num in range(1, max_pages + 1):
            if page_num == 1:
                url = f"{_BASE_URL}/{category}/"
            else:
                url = f"{_BASE_URL}/{category}/{page_num}/"

            html_text = self._get_page_html(url)
            if html_text is None:
                break

            soup = BeautifulSoup(html_text, "html.parser")
            articles = soup.select("article.type-post")
            if not articles:
                # Try alternate selectors for WordPress themes
                articles = soup.select("article")

            if not articles:
                logger.debug(
                    "e-Merge: no articles on %s page %d — stopping pagination",
                    category,
                    page_num,
                    extra={"phase": "discovery", "action": "pagination_end"},
                )
                break

            for article in articles:
                link = article.select_one("a[href]")
                if link:
                    href = link.get("href", "")
                    if href.startswith(_BASE_URL) or href.startswith("/"):
                        full_url = href if href.startswith("http") else _BASE_URL + href
                        # Skip category/archive pages — keep only single-post URLs
                        if f"/{category}/" not in full_url or full_url.rstrip("/") != f"{_BASE_URL}/{category}":
                            urls.append(full_url)

            if page_num < max_pages:
                time.sleep(random.uniform(_PAGE_DELAY_MIN, _PAGE_DELAY_MAX))

        # Deduplicate while preserving order
        seen: set[str] = set()
        result: list[str] = []
        for u in urls:
            if u not in seen:
                seen.add(u)
                result.append(u)
        return result

    # ── Detail page scraping ─────────────────────────────────────────────────

    def _fetch_detail(self, url: str, category: str) -> Job | None:
        html_text = self._get_page_html(url)
        if html_text is None:
            return None
        try:
            return _parse_detail_page(html_text, url, category)
        except Exception as exc:
            logger.debug(
                "e-Merge: failed to parse detail page url=%s: %s",
                url,
                exc,
                extra={"phase": "discovery", "action": "parse_error"},
            )
            return None

    # ── HTTP helper ──────────────────────────────────────────────────────────

    def _get_page_html(self, url: str) -> str | None:
        headers = {"User-Agent": _USER_AGENT, "Referer": _BASE_URL}

        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                response = httpx.get(
                    url,
                    headers=headers,
                    timeout=_TIMEOUT,
                    follow_redirects=True,
                )
                response.raise_for_status()
                return response.text
            except httpx.HTTPStatusError as exc:
                logger.warning(
                    "e-Merge HTTP %d url=%r (attempt %d/%d)",
                    exc.response.status_code,
                    url,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except httpx.RequestError as exc:
                logger.warning(
                    "e-Merge request error: %s url=%r (attempt %d/%d)",
                    exc,
                    url,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)

        return None


# ── Page parsing helpers ───────────────────────────────────────────────────────


def _parse_detail_page(html_text: str, url: str, category: str) -> Job | None:
    soup = BeautifulSoup(html_text, "html.parser")

    # ── WP post ID from CF7 hidden field ────────────────────────────────────
    post_id_input = soup.select_one('input[name="_wpcf7_container_post"]')
    post_id = post_id_input["value"].strip() if post_id_input else None

    if not post_id:
        # Fallback: extract from page URL or <body class="post-NNNN ...">
        body = soup.find("body")
        if body:
            classes = " ".join(body.get("class", []))
            m = re.search(r"\bpost-(\d+)\b", classes)
            if m:
                post_id = m.group(1)

    if not post_id:
        logger.debug(
            "e-Merge: cannot determine post_id for %s — skipping",
            url,
            extra={"phase": "discovery", "action": "no_post_id"},
        )
        return None

    external_id = f"emerge_{post_id}"

    # ── Title ────────────────────────────────────────────────────────────────
    h1 = soup.find("h1")
    title = h1.get_text(strip=True) if h1 else ""
    if not title:
        page_title = soup.find("title")
        if page_title:
            title = page_title.get_text(strip=True).split(" – ")[0].strip()
    if not title:
        return None

    # ── Description ─────────────────────────────────────────────────────────
    # WordPress content is in .entry-content or .post-content.
    # When the site uses the Elementor page builder, content is rendered by the
    # "Post Content" widget (.elementor-widget-theme-post-content), which wraps
    # .elementor-widget-container with the actual post body.
    content_div = soup.select_one(
        ".entry-content, .post-content, .job-description, "
        ".elementor-widget-theme-post-content .elementor-widget-container"
    )
    if content_div:
        description = content_div.get_text(separator=" ", strip=True)
    else:
        description = ""

    if not description:
        logger.warning(
            "e-Merge: empty description for %s — skipping (will retry next run)",
            url,
            extra={"phase": "discovery", "action": "empty_description"},
        )
        return None

    # ── Posted date ─────────────────────────────────────────────────────────
    posted_at = _parse_posted_date(soup)

    # ── Company name ─────────────────────────────────────────────────────────
    # e-Merge is the recruiter. Look for "Client:" / "Company:" / "Our client" in content.
    company_name = _extract_company(soup, description)

    # ── Salary ───────────────────────────────────────────────────────────────
    salary_min, salary_max = _extract_salary(title + " " + description)

    # ── Location ─────────────────────────────────────────────────────────────
    location = _extract_location(description)

    # ── Remote ───────────────────────────────────────────────────────────────
    remote = _is_remote(description, location)

    return Job(
        external_id=external_id,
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
        apply_url=url,
        url=url,
        tags=[category],
        posted_at=posted_at,
        raw={"post_id": post_id, "category": category},
    )


# ── Small utilities ────────────────────────────────────────────────────────────


def _parse_posted_date(soup: Any) -> datetime | None:
    """Extract post date from <time datetime="..."> or meta tags."""
    time_tag = soup.find("time", attrs={"datetime": True})
    if time_tag:
        try:
            dt = datetime.fromisoformat(time_tag["datetime"].replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except (ValueError, AttributeError):
            pass

    # meta published_time
    meta = soup.find("meta", property="article:published_time")
    if meta and meta.get("content"):
        try:
            dt = datetime.fromisoformat(meta["content"].replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.astimezone(timezone.utc)
        except (ValueError, AttributeError):
            pass

    return None


def _extract_company(soup: Any, description: str) -> str | None:
    """Try to extract the actual client company name from the listing."""
    # Look for "Client: Company Name" or "Our client, Company Name"
    m = re.search(
        r"(?:client\s*[:\-–]\s*|our client[,\s]+)([A-Z][^,\n\r.]{2,60})",
        description,
        re.IGNORECASE,
    )
    if m:
        candidate = m.group(1).strip().rstrip(",.")
        # Reject if it looks like a sentence fragment (too many spaces / lowercase words)
        if len(candidate.split()) <= 5:
            return candidate

    return None


def _extract_salary(text: str) -> tuple[int | None, int | None]:
    """Parse salary figures from title + description text.

    Handles shorthand: R720k → 720000, R1.4M / R1.4 million → 1400000.
    Returns (salary_min, salary_max).
    """
    matches = _SALARY_RE.findall(text)
    values: list[int] = []
    for raw_num, suffix in matches:
        # Normalise: remove spaces and commas, convert period decimal separator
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
    # Normalize to canonical capitalisation regardless of input case
    return m.group(1).title()  # e.g. "cape town" → "Cape Town", "remote" → "Remote"


def _is_remote(description: str, location: str | None) -> bool:
    combined = description.lower()
    if location:
        combined += " " + location.lower()
    return "remote" in combined or "work from home" in combined or "wfh" in combined
