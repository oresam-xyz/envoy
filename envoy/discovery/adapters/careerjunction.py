"""
Career Junction discovery adapter.

Primary adapter — scrapes careerjunction.co.za search results and detail pages.
No authentication required. Pure httpx + BeautifulSoup.

Career Junction is a South African job board owned by the Stepstone Group
(same platform as irishjobs.ie). It has no public API or RSS feed — discovery
uses two-phase HTML scraping:
  1. Search pages (/jobs/results/?Keywords={term}&Page={n}) — job URLs + metadata
  2. Detail pages (/{slug}-job-{id}.aspx) — full description, company name, apply URL

Search URL: GET https://www.careerjunction.co.za/jobs/results/?Keywords={term}&Page={n}
  25 results per page. Pagination ends when page returns 0 .module.job-result cards.

Job detail: JSON-LD <JobPosting> schema embedded on each detail page.
Apply URL: always /application/apply-link/{id} on the CJ domain (CJ-native apply flow).

Bot detection: PerimeterX in passive monitoring mode — pages load cleanly with
standard httpx requests.
"""

from __future__ import annotations

import html
import json
import logging
import random
import re
import time
from datetime import datetime, timezone
from typing import Any

import httpx
from bs4 import BeautifulSoup

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.precheck import safe_key
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.careerjunction")

_BASE_URL = "https://www.careerjunction.co.za"
_SEARCH_URL = f"{_BASE_URL}/jobs/results/"
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# Delay ranges (seconds) between requests to avoid rate limiting
_DETAIL_DELAY_MIN = 0.5
_DETAIL_DELAY_MAX = 1.5
_PAGE_DELAY_MIN = 2.0
_PAGE_DELAY_MAX = 4.0

_JOB_ID_RE = re.compile(r"-job-(\d+)\.aspx$", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^>]+>")
_LOGIN_PATH_RE = re.compile(r"/(accounts|login|signin|sign-in)", re.IGNORECASE)


@register
class CareerJunctionAdapter(BaseDiscoveryAdapter):
    """Scrapes careerjunction.co.za for job listings."""

    name = "careerjunction"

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
        cj_terms = self._config.discovery.careerjunction.search_terms
        if cj_terms:
            return list(cj_terms)
        candidate_roles = self._config.candidate.role_types
        if candidate_roles:
            return list(candidate_roles)
        logger.warning(
            "CareerJunction: no search terms available (profile missing or empty roles) — skipping",
            extra={"phase": "discovery", "action": "fetch_skip"},
        )
        return []

    def fetch(self) -> list[Job]:
        cj_cfg = self._config.discovery.careerjunction
        search_terms = self._get_search_terms()
        if not search_terms:
            return []

        results_wanted = cj_cfg.results_wanted
        seen_ids: set[str] = set()
        jobs: list[Job] = []

        for i, term in enumerate(search_terms, 1):
            logger.info(
                "CareerJunction: searching '%s' (%d/%d)",
                term, i, len(search_terms),
                extra={"phase": "discovery", "action": "term_search"},
            )

            # Pre-check: probe the first job ID before fetching all detail pages
            if self._db is not None:
                current_first_id = self._probe_first_id(term)
                stored_key = f"discovery.careerjunction.{safe_key(term)}.last_first_id"
                stored_first_id = self._db.get_setting(stored_key)
                if current_first_id is not None and current_first_id == stored_first_id:
                    logger.info(
                        "CareerJunction: '%s' first_id unchanged (%s) — skipping",
                        term, current_first_id,
                        extra={"phase": "discovery", "action": "precheck_skip"},
                    )
                    continue

            raw_urls = self._scrape_search_pages(term, results_wanted)
            for url, metadata in raw_urls:
                job_id = _extract_job_id(url)
                if not job_id:
                    continue
                ext_id = f"careerjunction_{job_id}"
                if ext_id in seen_ids:
                    continue
                seen_ids.add(ext_id)
                time.sleep(random.uniform(_DETAIL_DELAY_MIN, _DETAIL_DELAY_MAX))
                job = self._fetch_detail(url, job_id, metadata)
                if job is not None:
                    jobs.append(job)

            # State update: first ID from the top of the scraped results
            if self._db is not None and raw_urls:
                first_url = raw_urls[0][0]
                first_id = _extract_job_id(first_url)
                if first_id:
                    self._db.set_setting(
                        f"discovery.careerjunction.{safe_key(term)}.last_first_id", first_id
                    )

        logger.info(
            "CareerJunction fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ── Pre-check ────────────────────────────────────────────────────────────

    def _probe_first_id(self, term: str) -> str | None:
        """Return the first job ID from search page 1 for change detection.

        Returns None on any error so the caller proceeds with the full fetch.
        """
        html_text = self._get_page_html(
            _SEARCH_URL,
            params={"Keywords": term, "Page": 1},
            referer=_SEARCH_URL,
        )
        if html_text is None:
            return None
        try:
            soup = BeautifulSoup(html_text, "html.parser")
            card = soup.select_one(".module.job-result")
            if card:
                title_link = card.select_one(".job-result-title a")
                if title_link:
                    href = str(title_link.get("href", ""))
                    if href.startswith("/"):
                        return _extract_job_id(_BASE_URL + href)
        except Exception as exc:
            logger.debug("CareerJunction: probe failed for term=%r: %s", term, exc)
        return None

    # ── Search page scraping ─────────────────────────────────────────────────

    def _scrape_search_pages(
        self, term: str, results_wanted: int
    ) -> list[tuple[str, dict]]:
        """Scrape search result pages and return (detail_url, metadata) pairs."""
        collected: list[tuple[str, dict]] = []
        page = 1

        while len(collected) < results_wanted:
            params = {"Keywords": term, "Page": page}
            html_text = self._get_page_html(_SEARCH_URL, params=params, referer=_SEARCH_URL)
            if html_text is None:
                break

            soup = BeautifulSoup(html_text, "html.parser")
            cards = soup.select(".module.job-result")
            if not cards:
                break

            for card in cards:
                if len(collected) >= results_wanted:
                    break
                title_link = card.select_one(".job-result-title a")
                if not title_link:
                    continue
                href = title_link.get("href", "")
                if not href.startswith("/"):
                    continue
                full_url = _BASE_URL + href
                metadata = _parse_card_metadata(card)
                collected.append((full_url, metadata))

            page += 1
            time.sleep(random.uniform(_PAGE_DELAY_MIN, _PAGE_DELAY_MAX))

        return collected

    # ── Detail page scraping ─────────────────────────────────────────────────

    def _fetch_detail(
        self, url: str, job_id: str, metadata: dict
    ) -> Job | None:
        """Fetch a job detail page and return a normalised Job."""
        html_text = self._get_page_html(url, referer=_SEARCH_URL)
        if html_text is None:
            return None
        try:
            return _parse_detail_page(html_text, url, job_id, metadata)
        except Exception as exc:
            logger.debug(
                "CareerJunction: failed to parse detail page job_id=%s: %s",
                job_id,
                exc,
                extra={"phase": "discovery", "action": "parse_error"},
            )
            return None

    # ── HTTP helpers ─────────────────────────────────────────────────────────

    def _get_page_html(
        self,
        url: str,
        params: dict | None = None,
        referer: str | None = None,
    ) -> str | None:
        headers: dict[str, str] = {"User-Agent": _USER_AGENT}
        if referer:
            headers["Referer"] = referer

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
                final_path = str(response.url.path)
                if _LOGIN_PATH_RE.search(final_path):
                    logger.warning(
                        "CareerJunction redirected to login page url=%r final=%r — skipping",
                        url,
                        str(response.url),
                        extra={"phase": "discovery", "action": "login_redirect"},
                    )
                    return None
                return response.text
            except httpx.HTTPStatusError as exc:
                logger.warning(
                    "CareerJunction HTTP %d url=%r (attempt %d/%d)",
                    exc.response.status_code,
                    url,
                    attempt,
                    _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except httpx.RequestError as exc:
                logger.warning(
                    "CareerJunction request error: %s url=%r (attempt %d/%d)",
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


def _parse_card_metadata(card: Any) -> dict:
    """Extract lightweight metadata from a search-result card."""
    overview_items = [li.get_text(strip=True) for li in card.select(".job-result-overview li")]
    return {"overview": overview_items}


def _parse_detail_page(
    html_text: str, url: str, job_id: str, metadata: dict
) -> Job | None:
    soup = BeautifulSoup(html_text, "html.parser")

    # ── JSON-LD (primary source) ──────────────────────────────────────────────
    ld_data: dict = {}
    for script_tag in soup.find_all("script", type="application/ld+json"):
        try:
            raw_text = script_tag.string or ""
            # JSON-LD on CJ may contain control characters — sanitise first
            raw_text = raw_text.replace("\x00", "").replace("\r", "").replace("\n", " ")
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict) and parsed.get("@type") == "JobPosting":
                ld_data = parsed
                break
        except (json.JSONDecodeError, AttributeError):
            continue

    title = ld_data.get("title", "").strip()
    if not title:
        # Fallback: page <title> tag
        page_title = soup.find("title")
        if page_title:
            title = page_title.get_text(strip=True).split(" job in ")[0].strip()

    # Description from JSON-LD (HTML-encoded HTML — decode then strip tags)
    raw_desc = ld_data.get("description", "")
    description = _strip_html(_decode_html(raw_desc)).strip()

    # Dates
    posted_at = _parse_ld_date(ld_data.get("datePosted"))

    # ── Company name ─────────────────────────────────────────────────────────
    # The primary /companies/ anchor contains only an <img> (no text).
    # The "See all X jobs" sibling anchor carries the human-readable name.
    company_name = ""
    for a in soup.find_all("a", href=True):
        text = a.get_text(strip=True)
        if text.startswith("See all ") and text.endswith(" jobs"):
            company_name = text[8:-5]
            break
    if not company_name:
        # Fallback: derive from URL slug (/companies/{id}/{slug})
        company_link = soup.select_one('a[href*="/companies/"]')
        if company_link:
            slug = company_link["href"].rstrip("/").split("/")[-1]
            company_name = slug.replace("-", " ").title()

    # ── Apply URL ────────────────────────────────────────────────────────────
    apply_link = soup.select_one('a[href^="/application/apply-link/"]')
    apply_url = (_BASE_URL + apply_link["href"]) if apply_link else f"{_BASE_URL}/application/apply-link/{job_id}"

    # ── Location / salary / remote from overview items ───────────────────────
    overview = metadata.get("overview", [])
    location = _extract_location(overview)
    salary_min, salary_max, currency, salary_period = _extract_salary(overview)
    remote = _is_remote(overview, location)

    if not title:
        return None

    return Job(
        external_id=f"careerjunction_{job_id}",
        source="careerjunction",
        title=title,
        company_name=company_name,
        company_domain=None,
        location=location,
        remote=remote,
        salary_min=salary_min,
        salary_max=salary_max,
        currency=currency or ("ZAR" if salary_min or salary_max else None),
        salary_period=salary_period,
        description=description,
        apply_url=apply_url,
        url=url,
        tags=[],
        posted_at=posted_at,
        raw={"job_id": job_id, "ld_type": ld_data.get("@type"), "overview": overview},
    )


# ── Small utilities ────────────────────────────────────────────────────────────


def _extract_job_id(url: str) -> str | None:
    m = _JOB_ID_RE.search(url)
    return m.group(1) if m else None


def _decode_html(text: str) -> str:
    return html.unescape(text)


def _strip_html(text: str) -> str:
    return _TAG_RE.sub(" ", text)


def _parse_ld_date(value: str | None) -> datetime | None:
    if not value:
        return None
    # CJ uses "YYYY/MM/DD H:MM:SS AM/PM" format in JSON-LD
    for fmt in ("%Y/%m/%d %I:%M:%S %p", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            dt = datetime.strptime(value.strip(), fmt)
            return dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    # ISO fallback
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc)
    except (ValueError, AttributeError):
        return None


def _extract_location(overview: list[str]) -> str | None:
    """Return the location item from the overview list.

    Overview format: ["R Undisclosed", "Contract Intermediate EE position",
                      "Cape Town", "Posted 03 Apr 2026", "Expires in 8 days",
                      "Job 2635323 - Ref PTA000059"]
    """
    skip_patterns = re.compile(
        r"^R\s|position|Posted|Expires|Job\s\d|Ref\s|"
        r"^(Contract|Permanent|Part.?Time|Full.?Time|Freelance|Temporary|Internship)$",
        re.IGNORECASE,
    )
    for item in overview:
        if item and not skip_patterns.search(item):
            return item
    return None


def _extract_salary(overview: list[str]) -> tuple[int | None, int | None, str | None, str | None]:
    """Parse salary range from overview items like 'R 45 000 - R 60 000 pm'.

    Returns raw numeric values (NOT annualised) alongside the detected period
    so the scorer's ``to_annual()`` is the single annualisation point.
    """
    for item in overview:
        if not item.startswith("R"):
            continue
        if "Undisclosed" in item:
            return None, None, "ZAR", None
        item_lower = item.lower()
        is_monthly = any(m in item_lower for m in (" pm", "per month", "monthly", "/month"))
        period = "monthly" if is_monthly else "annual"
        # Try to extract numeric ranges
        numbers = re.findall(r"[\d\s]+", item.replace(",", ""))
        parsed = []
        for n in numbers:
            cleaned = n.replace(" ", "")
            if cleaned.isdigit() and len(cleaned) >= 4:
                parsed.append(int(cleaned))
        if len(parsed) >= 2:
            return parsed[0], parsed[1], "ZAR", period
        if len(parsed) == 1:
            return parsed[0], None, "ZAR", period
    return None, None, None, None


def _is_remote(overview: list[str], location: str | None) -> bool:
    """Infer remote status from overview or location."""
    combined = " ".join(overview).lower()
    if location:
        combined += " " + location.lower()
    return "remote" in combined or "work from home" in combined
