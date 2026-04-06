"""
Glassdoor enrichment provider.

Scrapes glassdoor.com for company rating, CEO approval rating, review count,
and interview signals using plain HTTP requests (httpx). Falls back to Playwright
if the use_playwright flag is set in config.

# ANTI-SCRAPING NOTES
#
# Glassdoor actively detects automated access. Mitigations applied:
# 1. Rotating realistic User-Agent pool (defined in http_scraper.py)
# 2. Accept-Language: en-US,en;q=0.9 header
# 3. Jitter added to tenacity retry wait (randomises retry timing)
# 4. Cookie jar preserved across requests within a session
#
# JSON-LD extraction (tries first):
#   Glassdoor embeds structured data in <script type="application/ld+json"> tags
#   on company overview pages. This works for ~60% of companies without JS.
#
# CSS fallback:
#   If JSON-LD is absent or incomplete, CSS-based extraction from the overview
#   page HTML is attempted.
#
# If Glassdoor changes its HTML structure, the integration tests will catch it.
# When a breakage is detected:
#   - Check EnrichmentResult.raw["ratings_html"] for the HTML snippet used
#   - Check EnrichmentResult.raw["url"] for the page that was fetched
#   - Check EnrichmentResult.raw["search_url"] for the search that was performed
#
# URL structure (as of 2024):
#   Search: https://www.glassdoor.com/Search/results.htm?keyword={name}&locId=0
#   Overview: https://www.glassdoor.com/Overview/Working-at-{slug}-EI_IE{id}.htm
#             OR https://www.glassdoor.com/employer/{slug}/
#   Interviews: https://www.glassdoor.com/Interview/{slug}-Interview-Questions-E{id}.htm
#
# SA domain (glassdoor.co.za):
#   Same page structure as .com. Searched as a fallback when .com returns no results.
#   May have stricter bot detection — test both httpx and Playwright paths.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import httpx

from envoy.enrichment.base import EnrichmentResult
from envoy.enrichment.providers.http_scraper import HttpScraperProvider

if TYPE_CHECKING:
    from envoy.discovery.schemas import Company

logger = logging.getLogger("envoy.enrichment.providers.glassdoor")

_SEARCH_URL = "https://www.glassdoor.com/Search/results.htm"
_OVERVIEW_URL_TEMPLATE = "https://www.glassdoor.com/Overview/Working-at-{slug}-EI_IE{company_id}.htm"
_SA_BASE = "https://www.glassdoor.co.za"


class GlassdoorProvider(HttpScraperProvider):
    """
    Enriches glassdoor_rating, glassdoor_ceo_approval, glassdoor_review_count,
    interview_difficulty, and interview_experience from Glassdoor.

    Extraction flow:
      1. Search glassdoor.com for the company by name
      2. Extract the first company result URL (contains /Overview/ or /employer/)
      3. Fetch the overview page
      4. Parse JSON-LD structured data first (most reliable)
      5. Fall back to CSS extraction if JSON-LD is absent/incomplete
      6. Best-effort: fetch the Interviews page for difficulty/experience signals

    The HTML snippet containing ratings is stored in EnrichmentResult.raw["ratings_html"]
    for diagnosability. If the snippet is absent, check raw["error"] for the
    specific selector that failed.
    """

    name = "glassdoor"
    fields = [
        "glassdoor_rating",
        "glassdoor_ceo_approval",
        "glassdoor_review_count",
        "interview_difficulty",
        "interview_experience",
    ]
    requires_js: bool = False  # instance attribute, overridden by runner from config

    def enrich(self, company: "Company") -> EnrichmentResult:
        start = time.monotonic()
        raw: dict = {}

        try:
            overview_url = self._search_company(company.name, raw)
            if not overview_url:
                # SA domain fallback — same page structure, different base domain
                raw["sa_fallback"] = True
                overview_url = self._search_company(company.name, raw, base=_SA_BASE)
            if not overview_url:
                elapsed_ms = int((time.monotonic() - start) * 1000)
                logger.debug(
                    "Glassdoor: company not found for %r",
                    company.name,
                    extra={"phase": "enrichment", "action": "provider_ok"},
                )
                return EnrichmentResult(
                    provider=self.name,
                    company_id=company.id,
                    success=True,
                    fields_updated=[],
                    duration_ms=elapsed_ms,
                    raw={**raw, "found": False},
                )

            raw["url"] = overview_url
            overview_html = self._get(overview_url).text
            parsed = self._parse_overview_page(overview_html, raw)

            fields_updated: list[str] = []

            if parsed.get("glassdoor_rating") is not None:
                company.glassdoor_rating = parsed["glassdoor_rating"]
                fields_updated.append("glassdoor_rating")

            if parsed.get("glassdoor_ceo_approval") is not None:
                company.glassdoor_ceo_approval = parsed["glassdoor_ceo_approval"]
                fields_updated.append("glassdoor_ceo_approval")

            if parsed.get("glassdoor_review_count") is not None:
                company.glassdoor_review_count = parsed["glassdoor_review_count"]
                fields_updated.append("glassdoor_review_count")

            # Best-effort: interview signals from Interviews tab
            interview_url = self._derive_interview_url(overview_url)
            if interview_url:
                try:
                    raw["interview_url"] = interview_url
                    interview_html = self._get(interview_url).text
                    interview_data = self._parse_interview_page(interview_html)
                    if interview_data.get("interview_difficulty") is not None:
                        company.interview_difficulty = interview_data["interview_difficulty"]
                        fields_updated.append("interview_difficulty")
                    if interview_data.get("interview_experience") is not None:
                        company.interview_experience = interview_data["interview_experience"]
                        fields_updated.append("interview_experience")
                except Exception as exc:
                    # Interview tab failure does not fail the main enrichment
                    logger.debug(
                        "Glassdoor: interview page fetch failed for %r: %s",
                        company.name,
                        exc,
                        extra={"phase": "enrichment", "action": "interview_fetch_failed"},
                    )
                    raw["interview_error"] = str(exc)

            elapsed_ms = int((time.monotonic() - start) * 1000)
            logger.info(
                "Glassdoor: enriched %r — rating=%s, ceo_approval=%s, fields=%r",
                company.name,
                company.glassdoor_rating,
                company.glassdoor_ceo_approval,
                fields_updated,
                extra={"phase": "enrichment", "action": "provider_ok"},
            )

            return EnrichmentResult(
                provider=self.name,
                company_id=company.id,
                success=True,
                fields_updated=fields_updated,
                duration_ms=elapsed_ms,
                raw=raw,
            )

        except Exception as exc:
            elapsed_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "Glassdoor: enrichment failed for %r: %s",
                company.name,
                exc,
                extra={"phase": "enrichment", "action": "provider_error"},
            )
            return EnrichmentResult(
                provider=self.name,
                company_id=company.id,
                success=False,
                error=str(exc),
                duration_ms=elapsed_ms,
                raw=raw,
            )

    def _search_company(
        self,
        company_name: str,
        raw: dict,
        *,
        base: str = "https://www.glassdoor.com",
    ) -> str | None:
        """
        Search Glassdoor for the company and return the first overview page URL.

        Returns None if no result is found.
        The `base` parameter controls which domain is searched (e.g. glassdoor.co.za
        for the SA fallback).
        """
        params = {
            "keyword": company_name,
            "locId": "0",  # worldwide results
        }
        search_url = f"{base}/Search/results.htm?keyword={company_name}&locId=0"
        raw["search_url"] = search_url
        raw["glassdoor_base"] = base

        try:
            response = self._get(f"{base}/Search/results.htm", params=params)
            html = response.text
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 403:
                raise RuntimeError(
                    f"Glassdoor blocked the request (403). "
                    f"Consider setting use_playwright: true in config. URL: {search_url}"
                ) from exc
            raise

        # Look for overview page links in the search results
        # Pattern: href containing /Overview/ or /employer/ on the searched domain
        base_host = re.escape(urlparse(base).netloc)
        overview_match = re.search(
            rf'href="(https?://{base_host}(?:/Overview/[^"]+|/employer/[^"]+))"',
            html,
        )
        if overview_match:
            return overview_match.group(1)

        # Also try relative URLs
        relative_match = re.search(
            r'href="(/(?:Overview|employer)/[^"]+)"',
            html,
        )
        if relative_match:
            return base + relative_match.group(1)

        return None

    def _parse_overview_page(self, html: str, raw: dict) -> dict:
        """
        Extract rating fields from a Glassdoor overview page.

        Tries JSON-LD first (most stable), falls back to regex/CSS extraction.
        Stores the relevant HTML snippet in raw["ratings_html"] for diagnosability.
        """
        result: dict = {}

        # Strategy 1: JSON-LD structured data
        json_ld = self._parse_json_ld(html)
        if json_ld:
            raw["extraction_method"] = "json_ld"
            rating = json_ld.get("aggregateRating", {}).get("ratingValue")
            review_count = json_ld.get("aggregateRating", {}).get("reviewCount")
            if rating is not None:
                try:
                    result["glassdoor_rating"] = round(float(rating), 1)
                except (ValueError, TypeError):
                    pass
            if review_count is not None:
                try:
                    result["glassdoor_review_count"] = int(review_count)
                except (ValueError, TypeError):
                    pass

        # Strategy 2: Regex extraction from known patterns
        if "glassdoor_rating" not in result:
            raw["extraction_method"] = "regex"
            # Look for rating patterns like: "3.8" near "rating" or "stars"
            rating_match = re.search(
                r'"ratingValue"\s*:\s*"?([\d.]+)"?',
                html,
            )
            if not rating_match:
                rating_match = re.search(
                    r'class="[^"]*rating[^"]*"[^>]*>\s*([\d.]+)\s*<',
                    html,
                    re.IGNORECASE,
                )
            if rating_match:
                try:
                    result["glassdoor_rating"] = round(float(rating_match.group(1)), 1)
                except (ValueError, TypeError):
                    pass

            review_match = re.search(
                r'"reviewCount"\s*:\s*(\d+)',
                html,
            )
            if not review_match:
                review_match = re.search(
                    r'([\d,]+)\s*(?:reviews?|Ratings)',
                    html,
                    re.IGNORECASE,
                )
            if review_match:
                try:
                    result["glassdoor_review_count"] = int(
                        review_match.group(1).replace(",", "")
                    )
                except (ValueError, TypeError):
                    pass

        # CEO approval — look for percentage patterns near "ceo" or "approve"
        ceo_match = re.search(
            r'(\d+)%\s*(?:approve|of employees)?[^<]*(?:CEO|chief executive)',
            html,
            re.IGNORECASE,
        )
        if not ceo_match:
            ceo_match = re.search(
                r'(?:CEO|chief executive)[^<]*?(\d+)%',
                html,
                re.IGNORECASE,
            )
        if ceo_match:
            try:
                result["glassdoor_ceo_approval"] = float(ceo_match.group(1))
            except (ValueError, TypeError):
                pass

        # Store a compact snippet for diagnosability (max 2000 chars around first rating mention)
        snippet_match = re.search(r'(rating|ratingValue|starRating)', html, re.IGNORECASE)
        if snippet_match:
            start_pos = max(0, snippet_match.start() - 200)
            end_pos = min(len(html), snippet_match.end() + 500)
            raw["ratings_html"] = html[start_pos:end_pos]
        else:
            raw["ratings_html"] = html[:500]

        return result

    def _parse_json_ld(self, html: str) -> dict | None:
        """Extract and parse JSON-LD structured data from the page."""
        # Find all <script type="application/ld+json"> blocks
        for match in re.finditer(
            r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>',
            html,
            re.DOTALL | re.IGNORECASE,
        ):
            try:
                data = json.loads(match.group(1))
                # Handle both single objects and arrays
                if isinstance(data, list):
                    for item in data:
                        if isinstance(item, dict) and item.get("aggregateRating"):
                            return item
                elif isinstance(data, dict) and data.get("aggregateRating"):
                    return data
            except (json.JSONDecodeError, ValueError):
                continue
        return None

    def _derive_interview_url(self, overview_url: str) -> str | None:
        """
        Derive the Interviews page URL from the overview URL.

        Glassdoor overview URL patterns:
          /Overview/Working-at-{slug}-EI_IE{id}.htm
          /employer/{slug}/

        Interviews URL patterns:
          /Interview/{slug}-Interview-Questions-E{id}.htm
          /Interview/{slug}-Interview-Questions-E{id}_P2.htm
        """
        # Infer base domain from the overview URL so SA pages get .co.za interview URLs
        _parsed = urlparse(overview_url)
        _base = f"{_parsed.scheme}://{_parsed.netloc}"

        # Pattern 1: EI_IE{id} style
        match = re.search(r'EI_IE(\d+)\.htm', overview_url)
        if match:
            company_id = match.group(1)
            slug_match = re.search(r'/Overview/Working-at-([^/]+)-EI_IE', overview_url)
            if slug_match:
                slug = slug_match.group(1)
                return f"{_base}/Interview/{slug}-Interview-Questions-E{company_id}.htm"

        # Pattern 2: /employer/{slug}/ style
        employer_match = re.search(r'/employer/([^/]+)/?', overview_url)
        if employer_match:
            slug = employer_match.group(1)
            return f"{_base}/Interview/{slug}-Interview-Questions.htm"

        return None

    def _parse_interview_page(self, html: str) -> dict:
        """Extract interview difficulty and experience from the Interviews page."""
        result: dict = {}

        # Difficulty: usually expressed as a number or text (Easy/Medium/Hard/Very Hard)
        difficulty_match = re.search(
            r'(?:difficulty|interview\s+difficulty)[^<]*?([\d.]+)\s*(?:out of|/\s*5)',
            html,
            re.IGNORECASE,
        )
        if difficulty_match:
            result["interview_difficulty"] = difficulty_match.group(1)
        else:
            diff_text_match = re.search(
                r'class="[^"]*difficulty[^"]*"[^>]*>\s*([^<]+)\s*<',
                html,
                re.IGNORECASE,
            )
            if diff_text_match:
                result["interview_difficulty"] = diff_text_match.group(1).strip()

        # Experience: positive/negative/neutral percentages
        exp_match = re.search(
            r'(\d+)%\s*(?:had\s+a\s+)?(?:positive|good)',
            html,
            re.IGNORECASE,
        )
        if exp_match:
            result["interview_experience"] = f"{exp_match.group(1)}% positive"

        return result
