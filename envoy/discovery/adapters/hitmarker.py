"""Hitmarker discovery adapter — game dev & esports job board.

Hitmarker uses a Typesense search backend. The API key (TSSK) is injected
server-side into every public page — no login, no browser required (Level 1).

Flow:
  1. GET https://hitmarker.net/jobs  →  extract TSSK from page HTML
  2. POST https://search.hitmarker.com/multi_search  →  paginated job JSON
  3. Map Typesense hit → Job; apply_url is the direct employer ATS URL

The TSSK is a read-only scoped key. It may rotate; re-fetch on each discovery run.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone
from urllib.parse import urlparse

import httpx

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.precheck import safe_key
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.hitmarker")

_JOBS_PAGE_URL = "https://hitmarker.net/jobs"
_SEARCH_URL    = "https://search.hitmarker.com/multi_search"
_COLLECTION    = "hitmarker_jobs_open"
_PER_PAGE      = 250
_MAX_PAGES     = 40      # safety cap — 40 × 250 = 10,000 jobs
_TIMEOUT       = 20.0
_RETRY_BACKOFF = [1.0, 2.0, 4.0]

_TSSK_RE = re.compile(r'TSSK\s*=\s*"([^"]+)"')

# Typesense contract id → Job role_type
_CONTRACT_MAP: dict[str, str] = {
    "fullTime":   "permanent",
    "partTime":   "permanent",
    "internship": "permanent",
    "contract":   "contract",
    "freelance":  "contract",
    "temp":       "contract",
}

# Salary currency symbol → ISO code
_CURRENCY_MAP: dict[str, str] = {
    "$": "USD",
    "£": "GBP",
    "€": "EUR",
    "A$": "AUD",
    "C$": "CAD",
}

_SALARY_RE = re.compile(
    r"([A-Z]?\$|£|€)([\d,]+)\s*[-–]\s*(?:[A-Z]?\$|£|€)?([\d,]+)"
)
_PERIOD_RE = re.compile(r"\bper\s+(year|annum|month|week|hour|day)\b", re.I)

_REMOTE_TERMS = frozenset({"remote", "anywhere", "worldwide", "global"})


@register
class HitmarkerAdapter(BaseDiscoveryAdapter):
    name = "hitmarker"

    def __init__(self, config: AppConfig, db: "DatabaseTracker | None" = None) -> None:
        self._config = config
        self._db = db

    def requires_credentials(self) -> bool:
        return False

    # ------------------------------------------------------------------
    # Public interface
    # ------------------------------------------------------------------

    def fetch(self) -> list[Job]:
        tssk = self._get_tssk()
        if not tssk:
            logger.warning(
                "Hitmarker: could not extract TSSK from page — skipping",
                extra={"phase": "discovery", "action": "tssk_missing"},
            )
            return []

        # Pre-check: probe total count with per_page=1 before full fetch
        if self._db is not None:
            current_count = self._probe_count(tssk)
            stored_count = self._db.get_setting("discovery.hitmarker.last_count")
            if current_count is not None and current_count == stored_count:
                logger.info(
                    "Hitmarker: count unchanged (%d) — skipping full fetch",
                    current_count,
                    extra={"phase": "discovery", "action": "precheck_skip"},
                )
                return []

        jobs: list[Job] = []
        seen: set[str] = set()
        total_found: int = 0

        for page in range(1, _MAX_PAGES + 1):
            hits, total = self._search_page(tssk, page)
            if not hits:
                break

            for hit in hits:
                doc = hit.get("document", {})
                ext_id = f"hitmarker_{doc.get('id', '')}"
                if ext_id in seen:
                    continue
                seen.add(ext_id)
                job = self._normalise(doc)
                if job:
                    jobs.append(job)

            total_found = total
            logger.info(
                "Hitmarker: page %d/%d → %d hits (total=%d, accumulated=%d)",
                page, -(-total // _PER_PAGE), len(hits), total, len(jobs),
                extra={"phase": "discovery", "action": "page_fetched"},
            )

            if len(hits) < _PER_PAGE or len(jobs) >= total:
                break

        logger.info(
            "Hitmarker: fetched %d jobs total",
            len(jobs),
            extra={"phase": "discovery", "action": "fetch_complete"},
        )

        if self._db is not None and total_found > 0:
            self._db.set_setting("discovery.hitmarker.last_count", total_found)

        return jobs

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _probe_count(self, tssk: str) -> int | None:
        """Return total job count via a minimal Typesense query (per_page=1).

        Returns None on any error — caller must proceed with full fetch.
        """
        body = {
            "searches": [{
                "collection": _COLLECTION,
                "q": "*",
                "per_page": 1,
                "page": 1,
            }]
        }
        try:
            resp = httpx.post(
                _SEARCH_URL,
                params={"x-typesense-api-key": tssk},
                json=body,
                timeout=_TIMEOUT,
                headers={"Content-Type": "application/json"},
            )
            if resp.status_code == 200:
                result = (resp.json().get("results") or [{}])[0]
                return result.get("found")
        except Exception as exc:
            logger.debug("Hitmarker: probe failed: %s", exc)
        return None

    def _get_tssk(self) -> str | None:
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                resp = httpx.get(
                    _JOBS_PAGE_URL,
                    timeout=_TIMEOUT,
                    follow_redirects=True,
                    headers={"User-Agent": "Mozilla/5.0 (compatible; job-agent/1.0)"},
                )
                if resp.status_code == 200:
                    m = _TSSK_RE.search(resp.text)
                    if m:
                        return m.group(1)
                    logger.warning("Hitmarker: TSSK pattern not found in page HTML")
                    return None
                if 400 <= resp.status_code < 500:
                    logger.warning("Hitmarker: HTTP %d fetching jobs page", resp.status_code)
                    return None
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                logger.debug("Hitmarker: TSSK fetch attempt %d error: %s", attempt, exc)
            if attempt < len(_RETRY_BACKOFF):
                time.sleep(backoff)
        logger.warning("Hitmarker: all retries exhausted fetching TSSK")
        return None

    def _search_page(self, tssk: str, page: int) -> tuple[list[dict], int]:
        """Return (hits, total_found) for the given page."""
        body = {
            "searches": [{
                "collection": _COLLECTION,
                "q": "*",
                "sort_by": "postDate:desc",
                "per_page": _PER_PAGE,
                "page": page,
            }]
        }
        for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
            try:
                resp = httpx.post(
                    _SEARCH_URL,
                    params={"x-typesense-api-key": tssk},
                    json=body,
                    timeout=_TIMEOUT,
                    headers={"Content-Type": "application/json"},
                )
                if resp.status_code == 200:
                    data = resp.json()
                    result = (data.get("results") or [{}])[0]
                    hits = result.get("hits", [])
                    total = result.get("found", 0)
                    return hits, total
                if resp.status_code == 401:
                    logger.warning(
                        "Hitmarker: Typesense 401 — TSSK may have rotated",
                    )
                    return [], 0
                if 400 <= resp.status_code < 500:
                    logger.warning("Hitmarker: Typesense HTTP %d on page %d", resp.status_code, page)
                    return [], 0
            except (httpx.ConnectError, httpx.TimeoutException, httpx.RemoteProtocolError) as exc:
                logger.debug("Hitmarker: search page %d attempt %d error: %s", page, attempt, exc)
            if attempt < len(_RETRY_BACKOFF):
                time.sleep(backoff)
        logger.warning("Hitmarker: all retries exhausted for search page %d", page)
        return [], 0

    def _normalise(self, doc: dict) -> Job | None:
        try:
            job_id = doc.get("id", "")
            title = (doc.get("title") or "").strip()
            if not title or not job_id:
                return None

            company = doc.get("jobCompany") or {}
            company_name = (company.get("title") or "").strip()
            company_url = company.get("url") or ""
            company_domain = _extract_domain(company_url)

            # Apply URL — direct ATS URL or mailto:
            app_type = doc.get("jobApplicationType", "url")
            if app_type == "email":
                email = doc.get("jobApplicationEmail") or ""
                apply_url = f"mailto:{email}" if email else ""
            else:
                apply_url = doc.get("jobApplicationUrl") or ""

            hitmarker_url = doc.get("url") or ""

            # Description — strip HTML
            desc_html = doc.get("jobDescriptionHtml") or doc.get("jobDescription") or ""
            description = _strip_html(desc_html)

            # Salary
            salary_str = doc.get("jobSalary") or ""
            salary_min, salary_max, currency, salary_period = _parse_salary(salary_str)

            # Role type
            contracts = doc.get("jobContract") or []
            contract_id = contracts[0].get("id", "") if contracts else ""
            role_type = _CONTRACT_MAP.get(contract_id, "unknown")

            # Posted at
            post_ts = doc.get("postDate")
            posted_at: datetime | None = None
            if post_ts:
                try:
                    posted_at = datetime.fromtimestamp(int(post_ts), tz=timezone.utc)
                except (ValueError, OSError):
                    pass

            # Location + remote
            locations = doc.get("jobLocation") or []
            remote, location_str = _parse_location(locations)

            # Tags
            tags = [t["title"] for t in (doc.get("jobTags") or []) if t.get("title")]

            return Job(
                external_id=f"hitmarker_{job_id}",
                source="hitmarker",
                title=title,
                company_name=company_name,
                company_domain=company_domain,
                location=location_str,
                remote=remote,
                salary_min=salary_min,
                salary_max=salary_max,
                currency=currency,
                salary_period=salary_period,
                description=description,
                apply_url=apply_url,
                url=hitmarker_url,
                tags=tags,
                role_type=role_type,
                posted_at=posted_at,
                raw=doc,
            )
        except Exception as exc:
            logger.debug(
                "Hitmarker: failed to normalise job id=%s: %s",
                doc.get("id"), exc,
            )
            return None


# ------------------------------------------------------------------
# Module-level helpers
# ------------------------------------------------------------------

def _extract_domain(url: str) -> str | None:
    if not url:
        return None
    try:
        host = urlparse(url).hostname or ""
        return host.removeprefix("www.") or None
    except Exception:
        return None


def _strip_html(html: str) -> str:
    text = re.sub(r"<[^>]+>", " ", html)
    return re.sub(r"\s+", " ", text).strip()


def _parse_salary(s: str) -> tuple[int | None, int | None, str | None, str | None]:
    if not s:
        return None, None, None, None
    m = _SALARY_RE.search(s)
    if not m:
        return None, None, None, None
    symbol = m.group(1)
    lo_str = m.group(2).replace(",", "")
    hi_str = m.group(3).replace(",", "")
    currency = _CURRENCY_MAP.get(symbol, "USD")
    try:
        lo = int(lo_str)
        hi = int(hi_str)
    except ValueError:
        return None, None, None, None

    period: str | None = None
    pm = _PERIOD_RE.search(s)
    if pm:
        word = pm.group(1).lower()
        period = {
            "year": "annual", "annum": "annual",
            "month": "monthly", "week": "weekly",
            "day": "daily", "hour": "hourly",
        }.get(word)

    return lo, hi, currency, period


def _parse_location(locations: list[dict]) -> tuple[bool, str | None]:
    """Return (is_remote, location_string)."""
    remote = False
    place_names: list[str] = []

    for loc in locations:
        loc_type = (loc.get("type") or "").lower()
        title = (loc.get("title") or "").strip()
        title_lower = title.lower()

        if loc_type == "remote" or any(t in title_lower for t in _REMOTE_TERMS):
            remote = True
        else:
            if title:
                place_names.append(title)

    location_str = ", ".join(place_names) if place_names else None
    return remote, location_str
