"""
Hacker News "Who is Hiring?" discovery adapter.

Fetches the monthly "Ask HN: Who is Hiring?" thread(s) via the public
HN Algolia API (no auth, no rate limits documented) and parses each
top-level comment into a Job record.

Comment format is freeform but structured posts follow the convention:
  Company | Title | Location [| Salary | Remote | ...]
  Description...
  Apply: https://...

Non-conforming posts (no "|" on first line) are silently skipped.
"""

from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timezone

import httpx
from bs4 import BeautifulSoup

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, register
from envoy.discovery.schemas import Job

logger = logging.getLogger("envoy.discovery.adapters.hn_who_is_hiring")

_ALGOLIA_SEARCH = "https://hn.algolia.com/api/v1/search"
_ALGOLIA_SEARCH_BY_DATE = "https://hn.algolia.com/api/v1/search_by_date"
_HN_ITEM_URL = "https://news.ycombinator.com/item?id={}"
_TIMEOUT = 15.0
_RETRY_DELAYS = (1.0, 2.0, 4.0)

_URL_PRIORITY_KEYWORDS = frozenset({
    "apply", "careers", "jobs", "work", "lever", "greenhouse",
    "ashby", "workable", "hire", "join",
})

_TECH_KEYWORDS = frozenset({
    "python", "go", "golang", "rust", "java", "kotlin", "scala",
    "javascript", "typescript", "react", "vue", "angular", "svelte",
    "node", "django", "flask", "fastapi", "rails", "spring",
    "postgres", "postgresql", "mysql", "mongodb", "redis", "kafka",
    "docker", "kubernetes", "aws", "gcp", "azure", "terraform",
    "graphql", "grpc", "sql", "nosql", "c++", "c#", ".net",
    "swift", "flutter", "llm", "ml", "ai", "pytorch", "tensorflow",
})

# parts[0] values that are job roles rather than company names (poster put role first).
# When matched, the parser rotates: parts[1] becomes company, parts[0] becomes title.
_ROLE_LEAD_RE = re.compile(
    r"^("
    r"(senior|junior|lead|staff|principal|founding|head\s+of|vp\b|director\s+of)\b"
    r"|\bphd\b|\bpostdoc\b"
    r"|hiring[\s:!]+"
    r"|we['\u2019]?re\s+hiring\b"
    r"|looking\s+for\b"
    r"|opening\s+for\b"
    r"|[\w\s]+(engineer|developer|architect|scientist|designer|analyst"
    r"|manager|specialist|researcher|position|role|\bae\b|\bswe\b|\bsde\b)$"
    r")",
    re.IGNORECASE,
)

# Patterns that may appear in the title slot but actually indicate location/type
_NON_TITLE_RE = re.compile(
    r"^(remote|hybrid|on.?site|onsite|contract|full.?time|part.?time|internship"
    r"|100\s*%\s*remote|fully\s*remote|globally\s*remote)$",
    re.IGNORECASE,
)

# YC batch badge, e.g. "(YC W24)", "(YC S17, NASDAQ: BLLN)", "(YC W21 | Series A)"
_YC_RE = re.compile(r"\s*\(YC [WSF]\d{2,4}[^)]*\)", re.IGNORECASE)

# Salary patterns: $180k, $180,000, $80-120k
# Capture an optional M/B suffix so we can reject non-salary dollar figures.
_SALARY_RE = re.compile(r"\$([\d,]+)\s*([kKmMbB])?")

# Phrases that indicate the preceding $ figure is NOT a salary
# (funding rounds, valuations, market sizes, revenue mentions)
_NON_SALARY_CONTEXT_RE = re.compile(
    r"\b(rais(?:ed|ing)|series\s+[a-z]|seed|funded|funding|round|valuat|revenue"
    r"|market|billion|trillion|vc|invest|capital)\b",
    re.IGNORECASE,
)

# Bare email address
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[a-zA-Z]{2,}")

# Obfuscated email: nick [at] company [dot] com  /  name(at)company(dot)io
_OBFUSCATED_EMAIL_RE = re.compile(
    r"([\w.+-]+)\s*[\[(]at[\])\s]\s*([\w.-]+)\s*[\[(]dot[\])\s]\s*([a-zA-Z]{2,})",
    re.IGNORECASE,
)

_GENERIC_EMAIL_PREFIXES = frozenset({
    "no-reply", "noreply", "support", "help", "info", "sales",
    "hello", "hi", "contact", "admin", "team",
})


@register
class HNWhoIsHiringAdapter(BaseDiscoveryAdapter):
    name = "hn_who_is_hiring"

    def __init__(self, config: AppConfig, db: "DatabaseTracker | None" = None) -> None:
        self._config = config
        self._db = db

    def requires_credentials(self) -> bool:
        return False

    def fetch(self) -> list[Job]:
        cfg = self._config.discovery.hn_who_is_hiring
        story_ids = self._get_story_ids(cfg.months_back)

        if not story_ids:
            logger.info(
                "No HN Who is Hiring threads found",
                extra={"phase": "discovery", "action": "hn_no_threads"},
            )
            return []

        jobs: list[Job] = []
        seen_ids: set[str] = set()

        for i, story_id in enumerate(story_ids):
            if i > 0:
                time.sleep(0.5)  # polite delay between threads

            # Pre-check: probe comment count for this story before full pagination
            if self._db is not None:
                current_count = self._probe_count(story_id)
                key = f"discovery.hn_who_is_hiring.{story_id}.last_count"
                stored_count = self._db.get_setting(key)
                if current_count is not None and current_count == stored_count:
                    logger.info(
                        "HN Who is Hiring: story %s count unchanged (%d) — skipping",
                        story_id, current_count,
                        extra={"phase": "discovery", "action": "precheck_skip"},
                    )
                    continue

            comments = self._get_comments(story_id)
            for comment in comments:
                job = self._parse_comment(comment, story_id)
                if job is not None and job.external_id not in seen_ids:
                    seen_ids.add(job.external_id)
                    jobs.append(job)

            # Update stored count after successful fetch
            if self._db is not None:
                nb_hits = self._probe_count(story_id)
                if nb_hits is not None:
                    self._db.set_setting(
                        f"discovery.hn_who_is_hiring.{story_id}.last_count", nb_hits
                    )

        logger.info(
            "HN Who is Hiring: fetched %d jobs from %d thread(s)",
            len(jobs),
            len(story_ids),
            extra={"phase": "discovery", "action": "hn_fetch_complete"},
        )
        return jobs

    # ------------------------------------------------------------------
    # Algolia API helpers
    # ------------------------------------------------------------------

    def _probe_count(self, story_id: str) -> int | None:
        """Return the total comment count for a story via hitsPerPage=0.

        Returns None on any error — caller must proceed with full fetch.
        """
        try:
            data = self._fetch_with_retry(
                _ALGOLIA_SEARCH,
                {"tags": f"comment,story_{story_id}", "hitsPerPage": 0},
            )
            return data.get("nbHits")
        except Exception as exc:
            logger.debug("HN Who is Hiring: probe failed for story %s: %s", story_id, exc)
        return None

    def _get_story_ids(self, months_back: int) -> list[str]:
        """Return objectIDs of the 'Who is Hiring?' threads for the relevant months."""
        # search_by_date returns results sorted newest-first; author tag narrows to whoishiring
        data = self._fetch_with_retry(
            _ALGOLIA_SEARCH_BY_DATE,
            {
                "tags": "ask_hn,author_whoishiring",
                "query": "who is hiring",
                "hitsPerPage": 30,
            },
        )
        hits = data.get("hits", [])

        now = datetime.now(tz=timezone.utc)
        # Build set of (year, month) pairs to include
        target_months: set[tuple[int, int]] = set()
        for delta in range(months_back + 1):
            # subtract delta months
            m = now.month - delta
            y = now.year
            while m <= 0:
                m += 12
                y -= 1
            target_months.add((y, m))

        story_ids: list[str] = []
        for hit in hits:
            # Exclude "who wants to be hired?" — we only want the hiring thread
            title = (hit.get("title") or "").lower()
            if "who is hiring" not in title:
                continue
            ca = hit.get("created_at", "")
            try:
                dt = datetime.fromisoformat(ca.replace("Z", "+00:00"))
            except ValueError:
                continue
            if (dt.year, dt.month) in target_months:
                story_ids.append(hit["objectID"])

        return story_ids

    def _get_comments(self, story_id: str) -> list[dict]:
        """Fetch top-level comments for a story (job posts, not replies)."""
        all_comments: list[dict] = []
        page = 0
        max_pages = 5

        while page < max_pages:
            data = self._fetch_with_retry(
                _ALGOLIA_SEARCH,
                {
                    "tags": f"comment,story_{story_id}",
                    "hitsPerPage": 1000,
                    "page": page,
                },
            )
            hits = data.get("hits", [])
            nb_pages = data.get("nbPages", 1)

            # Keep only direct replies to the story (not nested replies to other comments)
            # parent_id in the Algolia response is an int; story_id is a string
            story_id_int = int(story_id)
            for hit in hits:
                pid = hit.get("parent_id")
                if pid == story_id_int:
                    all_comments.append(hit)

            if page + 1 >= nb_pages:
                break
            page += 1

        return all_comments

    # ------------------------------------------------------------------
    # Comment parsing
    # ------------------------------------------------------------------

    def _parse_comment(self, comment: dict, story_id: str) -> Job | None:
        comment_id = comment.get("objectID", "")
        # Algolia stores comment body in 'comment_text', not 'text'
        raw_html = comment.get("comment_text") or ""
        if not raw_html.strip():
            return None

        soup = BeautifulSoup(raw_html, "html.parser")
        plain_text = soup.get_text(separator="\n")

        # First non-empty line must have "|" to be a structured post
        first_line = ""
        for line in plain_text.splitlines():
            stripped = line.strip()
            if stripped:
                first_line = stripped
                break

        if "|" not in first_line:
            return None

        parts = [p.strip() for p in first_line.split("|")]

        # Company name (first part), strip YC badge
        company_raw = parts[0] if parts else ""
        company_name = _YC_RE.sub("", company_raw).strip()
        if not company_name:
            return None

        # Some posters lead with their role rather than their company name, e.g.:
        #   "Senior Backend Engineer | Acme Corp | Remote"
        #   "HIRING: Frontend Dev | startup.io"
        # Detect this and rotate: parts[1] becomes company, parts[0] becomes title.
        if len(parts) >= 2 and _ROLE_LEAD_RE.search(company_name):
            rotated = _YC_RE.sub("", parts[1]).strip()
            if rotated and not _ROLE_LEAD_RE.search(rotated):
                parts = [rotated] + parts[1:]   # shift: parts[0] is now the company
                parts[1] = company_name          # put role in the title slot
                company_name = rotated

        # Title (second part) — check it isn't actually a URL, location, or type field
        title = "Software Engineer"
        location: str | None = None

        if len(parts) >= 2:
            candidate = parts[1].strip()
            if candidate.startswith("http") or candidate.startswith("www."):
                # Company posted their website URL as second field — skip it
                title_idx, loc_idx = 2, 3
            elif _NON_TITLE_RE.match(candidate):
                # Location/type in title slot
                location = candidate
                title_idx, loc_idx = 2, 3
            else:
                title = candidate or "Software Engineer"
                title_idx, loc_idx = None, 2

            if title_idx is not None and len(parts) > title_idx:
                title_candidate = parts[title_idx].strip()
                if title_candidate and not _NON_TITLE_RE.match(title_candidate) and not title_candidate.startswith("http"):
                    title = title_candidate

            if location is None and len(parts) > loc_idx:
                loc_candidate = parts[loc_idx].strip()
                if loc_candidate:
                    location = loc_candidate

        # Remote detection from first line
        remote = bool(
            re.search(r"\b(remote|distributed|anywhere)\b", first_line, re.IGNORECASE)
        )

        # Apply URL
        apply_url = self._extract_apply_url(soup, comment_id, plain_text)

        # Salary
        salary_min, salary_max = self._extract_salary(plain_text)

        # Tags
        lower_text = plain_text.lower()
        tags = sorted(kw for kw in _TECH_KEYWORDS if kw in lower_text)

        # Posted at
        posted_at: datetime | None = None
        ca = comment.get("created_at")
        if ca:
            try:
                posted_at = datetime.fromisoformat(ca.replace("Z", "+00:00"))
            except ValueError:
                pass

        # Contact extraction
        hn_author = comment.get("author") or ""
        contact_email, contact_confidence = self._extract_contact(plain_text)
        company_website = self._extract_company_website(soup)

        return Job(
            external_id=f"hn_{comment_id}",
            source="hn_who_is_hiring",
            title=title,
            company_name=company_name,
            location=location,
            remote=remote,
            salary_min=salary_min,
            salary_max=salary_max,
            currency="USD",
            description=plain_text[:4000],
            apply_url=apply_url,
            url=_HN_ITEM_URL.format(comment_id),
            tags=tags,
            posted_at=posted_at,
            raw={
                "comment_id": comment_id,
                "story_id": story_id,
                "hn_author": hn_author,
                "contact_email": contact_email,
                "contact_confidence": contact_confidence,
                "company_website": company_website,
                "text": plain_text[:4000],
            },
        )

    def _extract_contact(self, plain_text: str) -> tuple[str | None, float]:
        """Extract contact email from post text. Returns (email, confidence)."""
        # Direct bare email
        match = _EMAIL_RE.search(plain_text)
        if match:
            return match.group(), 0.95

        # Obfuscated: nick [at] company [dot] com
        match = _OBFUSCATED_EMAIL_RE.search(plain_text)
        if match:
            email = f"{match.group(1).strip()}@{match.group(2).strip()}.{match.group(3).strip()}"
            email = email.replace(" ", "")
            return email, 0.90

        return None, 0.0

    def _extract_company_website(self, soup: BeautifulSoup) -> str | None:
        """Return the first link that looks like a company homepage (not HN, not apply URL)."""
        for a in soup.find_all("a", href=True):
            href = str(a["href"])
            if "news.ycombinator.com" in href:
                continue
            href_lower = href.lower()
            if any(kw in href_lower for kw in _URL_PRIORITY_KEYWORDS):
                continue
            if href.startswith("http"):
                return href
        return None

    def _extract_apply_url(
        self, soup: BeautifulSoup, comment_id: str, plain_text: str
    ) -> str:
        links = [a["href"] for a in soup.find_all("a", href=True)]

        # Priority 1: URL containing job/apply keywords
        for href in links:
            href_lower = href.lower()
            if any(kw in href_lower for kw in _URL_PRIORITY_KEYWORDS):
                return href

        # Priority 2: first non-HN URL
        for href in links:
            if "news.ycombinator.com" not in href:
                return href

        # Priority 3: bare email address in plain text
        email_match = _EMAIL_RE.search(plain_text)
        if email_match:
            return f"mailto:{email_match.group()}"

        # Fallback: HN comment URL (triggers unknown_ats in runner)
        return _HN_ITEM_URL.format(comment_id)

    def _extract_salary(self, text: str) -> tuple[int | None, int | None]:
        values: list[int] = []
        for m in _SALARY_RE.finditer(text):
            suffix = (m.group(2) or "").lower()
            # Reject M/B — always funding/valuation, never salary
            if suffix in ("m", "b"):
                continue
            # Reject if the same sentence contains fundraising / valuation language.
            # Find sentence boundaries by splitting on ". " or "\n".
            sent_start = max(text.rfind(". ", 0, m.start()), text.rfind("\n", 0, m.start())) + 1
            sent_end = m.end() + 80
            sentence = text[sent_start:sent_end]
            if _NON_SALARY_CONTEXT_RE.search(sentence):
                continue
            raw = int(m.group(1).replace(",", ""))
            if suffix == "k" and raw < 2000:
                raw *= 1000
            # Ignore implausibly small figures (< $10k) — likely not a salary
            if raw < 10000:
                continue
            values.append(raw)
            if len(values) == 2:
                break

        if not values:
            return None, None
        if len(values) == 1:
            return values[0], None
        return min(values), max(values)

    # ------------------------------------------------------------------
    # HTTP
    # ------------------------------------------------------------------

    def _fetch_with_retry(self, url: str, params: dict) -> dict:
        last_exc: Exception | None = None
        for attempt, delay in enumerate([0.0] + list(_RETRY_DELAYS)):
            if delay:
                time.sleep(delay)
            try:
                resp = httpx.get(url, params=params, timeout=_TIMEOUT)
                resp.raise_for_status()
                return resp.json()
            except (httpx.ConnectError, httpx.TimeoutException, httpx.HTTPStatusError) as exc:
                last_exc = exc
                logger.warning(
                    "HN Algolia request failed (attempt %d): %s",
                    attempt + 1,
                    exc,
                    extra={"phase": "discovery", "action": "hn_retry"},
                )
        logger.error(
            "HN Algolia request exhausted retries: %s",
            last_exc,
            extra={"phase": "discovery", "action": "hn_fetch_failed"},
        )
        return {}
