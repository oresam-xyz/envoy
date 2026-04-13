"""
PeoplePerHour (PPH) discovery adapter.

Scrapes freelance project listings from peopleperhour.com — no credentials,
no browser required (Level 1 — pure httpx, server-side rendered).

NOTE: PPH's ?search= parameter is non-functional — all keyword queries return
the same latest-listing feed regardless of the search term.  The adapter
therefore ignores CandidateProfile.roles entirely and scrapes a fixed set of
relevant tech subcategory pages instead.

Two-pass approach:
  1. Category pages (/freelance-jobs/{subcat}?sort=latest&location=remote&page=N)
     → collect job detail URLs + basic metadata (~20 per page)
  2. Per-job detail page → full description, GBP budget, experience level, tags

Vague requirement filter applied after detail fetch — projects with
deliberately vague briefs ("I'll give you the material") are dropped before
they reach scoring.

URL pattern:
  https://www.peopleperhour.com/freelance-jobs/{cat}/{subcat}/{slug}-{id}
  external_id = "pph_{numeric_id}"

Enable via config:
  discovery:
    sources:
      peopleperhour: true
    peopleperhour:
      max_pages: 3   # pages per category (~20 jobs/page)
      max_jobs: 60   # cap per category
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone, timedelta

import httpx
from bs4 import BeautifulSoup

from typing import TYPE_CHECKING

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

if TYPE_CHECKING:
    from envoy.llm.client import GroqClient

logger = logging.getLogger("envoy.discovery.adapters.peopleperhour")

_BASE_URL = "https://www.peopleperhour.com"
_SEARCH_URL = f"{_BASE_URL}/freelance-jobs"

# PPH tech subcategories that produce relevant listings.
# The ?search= param is non-functional — scrape categories instead.
_TECH_CATEGORIES = [
    "technology-programming/programming-coding",
    "technology-programming/data-science-analysis",
    "technology-programming/website-development",
    "technology-programming/databases",
    "technology-programming/mobile-app-development",
]
_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]
_DETAIL_DELAY = 0.4  # seconds between detail page fetches

_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# Matches the numeric job ID at the end of a PPH job URL:
# /freelance-jobs/technology-programming/.../some-title-4487180
_JOB_ID_RE = re.compile(r"-(\d{5,})$")

# Vague requirements patterns — listings that deliberately defer all detail
# e.g. "I'll give you the material", "details to follow", "TBD"
_VAGUE_RE = re.compile(
    r"(give\s+(?:you|u)\s+(?:the\s+)?(?:material|content|details|assets)"
    r"|will\s+provide\s+(?:later|material|details|content|assets|everything)"
    r"|i.?ll\s+(?:send|share|give|provide)\s+(?:you|u)\s+(?:more\s+)?(?:details|material|content|info)"
    r"|\btbd\b"
    r"|to\s+be\s+discuss(?:ed)?"
    r"|details?\s+to\s+(?:be\s+)?follow"
    r"|will\s+share\s+(?:more\s+)?(?:details|info|content)"
    r"|we.?ll\s+discuss\s+(?:later|further|in\s+detail)"
    r"|more\s+details\s+(?:to\s+)?follow"
    r"|content\s+will\s+be\s+provided"
    r"|make\s+me\s+a\s+(?:website|app|tool))",
    re.IGNORECASE,
)

_MIN_DESCRIPTION_CHARS = 150


def _is_vague(description: str) -> bool:
    """Return True if the description looks like a vague / content-deferred brief."""
    stripped = description.strip()
    if len(stripped) < _MIN_DESCRIPTION_CHARS:
        return True
    return bool(_VAGUE_RE.search(stripped))


def _extract_job_id(url: str) -> str | None:
    """Extract the numeric job ID from the end of a PPH job URL."""
    m = _JOB_ID_RE.search(url.rstrip("/").split("?")[0])
    return m.group(1) if m else None


def _parse_budget_gbp(text: str) -> tuple[int | None, bool]:
    """Parse '£100', '£50/hr', 'APPROX. $135' etc.

    Returns (amount_gbp, is_hourly).  amount_gbp is None if not parseable.
    """
    text = text.strip()
    is_hourly = "/hr" in text.lower() or "per hour" in text.lower() or "/hour" in text.lower()
    # Extract first £ amount
    m = re.search(r"£\s*([\d,]+)", text)
    if m:
        try:
            return int(m.group(1).replace(",", "")), is_hourly
        except ValueError:
            pass
    return None, is_hourly


def _parse_budget_usd(text: str) -> tuple[int | None, bool]:
    """Parse '$135', '$101 /hr' from listing cards (USD approximation)."""
    text = text.strip()
    is_hourly = "/hr" in text.lower()
    m = re.search(r"\$([\d,]+)", text)
    if m:
        try:
            return int(m.group(1).replace(",", "")), is_hourly
        except ValueError:
            pass
    return None, is_hourly


def _parse_relative_time(text: str) -> datetime | None:
    """Parse '19 minutes ago', '3 hours ago', '2 days ago' into UTC datetime."""
    now = datetime.now(tz=timezone.utc)
    text = text.lower().strip()
    patterns = [
        (r"(\d+)\s+minute", timedelta(minutes=1)),
        (r"(\d+)\s+hour", timedelta(hours=1)),
        (r"(\d+)\s+day", timedelta(days=1)),
        (r"(\d+)\s+week", timedelta(weeks=1)),
    ]
    for pat, unit in patterns:
        m = re.search(pat, text)
        if m:
            return now - unit * int(m.group(1))
    if "an hour" in text or "a hour" in text:
        return now - timedelta(hours=1)
    if "a minute" in text or "just now" in text:
        return now - timedelta(minutes=1)
    return None


@register
class PeoplePerHourAdapter(BaseDiscoveryAdapter):
    """Primary discovery adapter for peopleperhour.com.

    Searches PPH for freelance projects matching each of the candidate's role
    search terms.  Results are filtered for vague briefs, then deduplicated
    across search terms by ``external_id``.
    """

    name = "peopleperhour"

    def __init__(
        self,
        config: AppConfig,
        db: "DatabaseTracker | None" = None,
        llm: "GroqClient | None" = None,
    ) -> None:
        self._config = config
        self._db = db
        self._resolver = None
        if db is not None:
            from envoy.discovery.slug_resolver import SlugResolver
            self._resolver = SlugResolver("peopleperhour", db, llm)
        self._client = httpx.Client(
            headers={
                "User-Agent": _USER_AGENT,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "en-GB,en;q=0.9",
            },
            timeout=_TIMEOUT,
            follow_redirects=True,
        )

    def __del__(self) -> None:
        try:
            self._client.close()
        except Exception:
            pass

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        pph_cfg = self._config.discovery.peopleperhour

        if self._resolver is not None:
            from envoy.candidate.profile import load_profile
            profile = load_profile(self._db)
            if profile and profile.roles:
                categories = self._resolver.get_slugs(profile)
            else:
                categories = list(_TECH_CATEGORIES)
        else:
            categories = list(_TECH_CATEGORIES)

        seen_ids: set[str] = set()
        jobs: list[Job] = []

        for i, category in enumerate(categories, 1):
            logger.info(
                "PeoplePerHour: scraping category '%s' (%d/%d)",
                category, i, len(categories),
                extra={"phase": "discovery", "action": "category_scrape"},
            )
            cat_jobs = self._fetch_category(category, pph_cfg.max_pages, pph_cfg.max_jobs)
            for job in cat_jobs:
                if job.external_id not in seen_ids:
                    seen_ids.add(job.external_id)
                    jobs.append(job)

        logger.info(
            "PeoplePerHour fetched %d jobs",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete", "count": len(jobs)},
        )
        return jobs

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _fetch_category(self, category: str, max_pages: int, max_jobs: int) -> list[Job]:
        stub_list: list[dict] = []
        category_url = f"{_SEARCH_URL}/{category}"

        for page in range(1, max_pages + 1):
            params = {
                "sort": "latest",
                "location": "remote",
                "page": str(page),
            }
            html = self._get_page(category_url, params)
            if html is None:
                break

            listings = self._parse_listing_page(html)
            stub_list.extend(listings)

            if len(listings) < 15:  # last page (fewer results than a full page)
                break

            if len(stub_list) >= max_jobs:
                break

        stub_list = stub_list[:max_jobs]

        # Pass 2: fetch detail pages for full description + GBP budget
        jobs: list[Job] = []
        for stub in stub_list:
            detail = self._fetch_detail(stub)
            if detail is not None:
                jobs.append(detail)
            time.sleep(_DETAIL_DELAY)

        return jobs

    def _parse_listing_page(self, html: str) -> list[dict]:
        """Parse the search results page.  Returns a list of stub dicts."""
        soup = BeautifulSoup(html, "html.parser")
        stubs: list[dict] = []

        # Job cards are <li> elements in the main results <ul>
        # Each has a heading with a link whose href contains a numeric ID
        for li in soup.select("li"):
            link = li.find("a", href=re.compile(r"/freelance-jobs/.+-\d{5,}"))
            if link is None:
                continue
            href = link.get("href", "")
            if not href.startswith("http"):
                href = _BASE_URL + href

            job_id = _extract_job_id(href)
            if not job_id:
                continue

            title = link.get_text(strip=True)
            if not title:
                continue

            # Description snippet — look for the nearest plain text block
            snippet_el = li.find(lambda tag: tag.name in ("p", "span", "div")
                                  and len(tag.get_text(strip=True)) > 30
                                  and "ago" not in tag.get_text())
            snippet = snippet_el.get_text(strip=True)[:200] if snippet_el else ""

            # Budget — find "$X" or "$X /hr" text nodes in the card
            budget_text = ""
            for el in li.find_all(string=re.compile(r"\$\d+")):
                budget_text = el.strip()
                break
            budget_usd, is_hourly = _parse_budget_usd(budget_text)

            # Posted-at
            time_el = li.find(string=re.compile(r"ago|hour|minute|day|week"))
            posted_at = _parse_relative_time(time_el) if time_el else None

            # Proposal count
            proposals_el = li.find(string=re.compile(r"\d+\s+proposal"))
            proposals = 0
            if proposals_el:
                m = re.search(r"(\d+)", proposals_el)
                proposals = int(m.group(1)) if m else 0

            stubs.append({
                "job_id": job_id,
                "url": href,
                "title": title,
                "snippet": snippet,
                "budget_usd": budget_usd,
                "is_hourly": is_hourly,
                "posted_at": posted_at,
                "proposals": proposals,
            })

        return stubs

    def _fetch_detail(self, stub: dict) -> Job | None:
        """Fetch the detail page for a job stub and return a normalised Job."""
        html = self._get_page(stub["url"])
        if html is None:
            return None

        try:
            return self._parse_detail_page(stub, html)
        except Exception:
            logger.debug(
                "PeoplePerHour: failed to parse detail page for id=%s url=%s",
                stub["job_id"], stub["url"],
                exc_info=True,
                extra={"phase": "discovery", "action": "parse_error"},
            )
            return None

    def _parse_detail_page(self, stub: dict, html: str) -> Job | None:
        soup = BeautifulSoup(html, "html.parser")

        # Full description — try multiple selectors; PPH class names have changed over time.
        desc_el = (
            soup.find("div", class_="project-description")
            or soup.find("div", class_=re.compile(r"project.?description", re.I))
            or soup.find("div", class_=re.compile(r"job.?description", re.I))
            or soup.find("div", class_=re.compile(r"hourlieslist__description|listing.?body", re.I))
            or soup.find("div", attrs={"data-testid": re.compile(r"description", re.I)})
        )
        if desc_el is None:
            # Fallback: largest text container — but skip any element that contains a
            # <script> child, which would pull in PPH's serialised React state blob.
            candidates = []
            for el in soup.find_all(["div", "section", "article"]):
                if el.find("script"):
                    continue
                text = el.get_text(strip=True)
                if len(text) < 200 or len(list(el.children)) >= 20:
                    continue
                # Skip elements whose text looks like JavaScript
                if "Window." in text or "Pphreact" in text:
                    continue
                candidates.append(el)
            desc_el = max(candidates, key=lambda el: len(el.get_text(strip=True)), default=None)

        description = ""
        if desc_el:
            description = re.sub(r"\s+", " ", desc_el.get_text(separator=" ")).strip()

        # Vague filter — skip before any DB write
        if _is_vague(description or stub.get("snippet", "")):
            logger.debug(
                "PeoplePerHour: dropping vague listing id=%s title=%r",
                stub["job_id"], stub["title"],
                extra={"phase": "discovery", "action": "vague_filter"},
            )
            return None

        # GBP budget from detail page (more authoritative than USD approx on listing)
        salary_min: int | None = None
        salary_max: int | None = None
        salary_period = "fixed"
        currency = "GBP"

        budget_el = soup.find(string=re.compile(r"£\s*\d+"))
        if budget_el:
            amount, is_hourly = _parse_budget_gbp(str(budget_el))
            if amount is not None:
                salary_min = salary_max = amount
                salary_period = "hourly" if is_hourly else "fixed"
        elif stub.get("budget_usd"):
            # Fall back to USD approximation — mark as USD
            salary_min = salary_max = stub["budget_usd"]
            currency = "USD"
            salary_period = "hourly" if stub.get("is_hourly") else "fixed"

        # Experience level
        exp_el = soup.find(string=re.compile(r"Experience Level", re.I))
        experience_level = ""
        if exp_el and exp_el.parent:
            sib = exp_el.parent.find_next_sibling()
            if sib:
                experience_level = sib.get_text(strip=True)
            else:
                # Sometimes inline: "Experience Level: Expert"
                full = exp_el.parent.get_text(strip=True)
                m = re.search(r"Experience Level[:\s]+(\w+)", full, re.I)
                experience_level = m.group(1) if m else ""

        # Tags from "Related Project Searches" section
        tags: list[str] = []
        related_el = soup.find(string=re.compile(r"Related Project", re.I))
        if related_el and related_el.parent:
            container = related_el.parent.find_next("div") or related_el.parent.parent
            if container:
                tags = [a.get_text(strip=True) for a in container.find_all("a")][:10]

        # Poster name — used as company_name (PPH shows "by {name}" on every listing)
        poster_name = ""
        name_el = soup.find(class_="member-short-name")
        if name_el:
            poster_name = name_el.get_text(strip=True)

        # Client location — look for "UNITED KINGDOM" / country in the sidebar
        location: str | None = None
        for el in soup.find_all(string=re.compile(r"UNITED KINGDOM|UNITED STATES|SOUTH AFRICA|AUSTRALIA|CANADA|IRELAND", re.I)):
            location = el.strip().title()
            break

        # Status — "OPEN FOR PROPOSALS" check
        status_el = soup.find(string=re.compile(r"OPEN FOR PROPOSALS|CLOSED|NO LONGER ACCEPTING", re.I))
        if status_el and re.search(r"CLOSED|NO LONGER", status_el, re.I):
            logger.debug(
                "PeoplePerHour: skipping closed listing id=%s",
                stub["job_id"],
                extra={"phase": "discovery", "action": "closed_listing"},
            )
            return None

        return Job(
            external_id=f"pph_{stub['job_id']}",
            source="peopleperhour",
            title=stub["title"],
            company_name=poster_name or "PeoplePerHour",
            company_domain=None,
            location=location or "Remote",
            remote=True,            # we only search ?location=remote
            salary_min=salary_min,
            salary_max=salary_max,
            currency=currency,
            salary_period=salary_period,
            description=description or stub.get("snippet", ""),
            apply_url=stub["url"],
            url=stub["url"],
            tags=tags,
            posted_at=stub.get("posted_at"),
            raw={
                "proposals": stub.get("proposals", 0),
                "experience_level": experience_level,
                "budget_usd": stub.get("budget_usd"),
                "is_hourly": stub.get("is_hourly", False),
            },
        )

    # ------------------------------------------------------------------
    # HTTP helpers
    # ------------------------------------------------------------------

    def _get_page(self, url: str, params: dict | None = None) -> str | None:
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                resp = self._client.get(url, params=params)
                if resp.status_code == 200:
                    return resp.text
                if 400 <= resp.status_code < 500:
                    logger.warning(
                        "PeoplePerHour: HTTP %d for %s — not retrying",
                        resp.status_code, url,
                        extra={"phase": "discovery", "action": "http_4xx"},
                    )
                    return None
                logger.warning(
                    "PeoplePerHour: HTTP %d for %s (attempt %d/%d)",
                    resp.status_code, url, attempt, _MAX_RETRIES,
                    extra={"phase": "discovery", "action": "http_error"},
                )
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                logger.debug(
                    "PeoplePerHour: request error attempt %d: %s",
                    attempt, exc,
                    extra={"phase": "discovery", "action": "request_error"},
                )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)

        logger.warning(
            "PeoplePerHour: all retries exhausted for %s",
            url,
            extra={"phase": "discovery", "action": "retries_exhausted"},
        )
        return None
