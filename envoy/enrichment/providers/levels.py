"""
Levels.fyi enrichment provider.

Fetches engineering salary percentiles from the levels.fyi dataset by calling
the internal API that the levels.fyi React frontend uses.

# ENDPOINT DISCOVERY
#
# Levels.fyi does not have a public API. The internal endpoint was observed via
# browser devtools (Chrome DevTools → Network tab → XHR/Fetch) as of early 2024:
#
#   Observed request (verify via devtools if this stops working):
#   POST https://www.levels.fyi/js/salaryData.json  (public static file, older format)
#   OR
#   GET  https://www.levels.fyi/api/v2/salary/data?company={name}&jobTitle=Software+Engineer
#
#   The React frontend fetches salary aggregates for a company via:
#   GET  https://www.levels.fyi/api/v2/salary/benchmarks?company={name}&jobTitle=Software+Engineer&country=US
#
# How to re-discover the endpoint when it breaks:
#   1. Open https://www.levels.fyi/company/stripe/ in Chrome with DevTools open
#   2. Go to Network tab, filter by Fetch/XHR
#   3. Look for requests returning JSON with salary data (p50, median, percentiles)
#   4. Copy the full request URL and update _PRIMARY_API_URL and _build_params() below
#
# No authentication is required for aggregate compensation data.
# Data is US-centric; international salaries may not be present.
"""

from __future__ import annotations

import logging
import re
import time
from typing import TYPE_CHECKING, Any

import httpx

from envoy.enrichment.base import EnrichmentResult
from envoy.enrichment.providers.http_scraper import HttpScraperProvider

if TYPE_CHECKING:
    from envoy.discovery.schemas import Company

logger = logging.getLogger("envoy.enrichment.providers.levels")

# Primary internal API endpoint (verify via devtools if this stops working)
# The GET endpoint is more stable than the POST variant observed in some sessions.
_PRIMARY_API_URL = "https://www.levels.fyi/api/v2/salary/benchmarks"

# Fallback: company page for HTML scraping
_FALLBACK_URL_TEMPLATE = "https://www.levels.fyi/company/{slug}/"


class LevelsFyiProvider(HttpScraperProvider):
    """
    Enriches eng_salary_p25, eng_salary_p50, eng_salary_p75, equity_typical,
    and bonus_typical from levels.fyi salary data.

    Primary approach: GET the internal benchmarks API endpoint.
    Fallback: scrape the company page HTML compensation table.

    All salary values are stored as integers in USD (total compensation).
    equity_typical and bonus_typical are human-readable strings (e.g. "150000/yr RSU").

    If the company is not found on Levels.fyi or data is insufficient, returns
    success=True with fields_updated=[] — absence of data is meaningful (the
    company may be too small or non-tech-focused).

    # BREAKAGE SIGNALS
    # - HTTP 404 on _PRIMARY_API_URL → endpoint changed, re-discover via devtools
    # - Empty "data" or "salaries" key in response → company not indexed
    # - All None salary fields → normal for small/non-tech companies
    """

    name = "levels_fyi"
    fields = [
        "eng_salary_p25",
        "eng_salary_p50",
        "eng_salary_p75",
        "equity_typical",
        "bonus_typical",
    ]

    def enrich(self, company: "Company") -> EnrichmentResult:
        start = time.monotonic()
        raw: dict = {}

        try:
            data = self._call_api(company.name, raw)

            if data is None:
                # Try fallback HTML scrape
                data = self._scrape_fallback(company.name, raw)

            if data is None:
                elapsed_ms = int((time.monotonic() - start) * 1000)
                logger.debug(
                    "Levels.fyi: no data found for %r",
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

            parsed = self._parse_salary_data(data)
            fields_updated: list[str] = []

            if parsed.get("eng_salary_p25") is not None:
                company.eng_salary_p25 = parsed["eng_salary_p25"]
                fields_updated.append("eng_salary_p25")
            if parsed.get("eng_salary_p50") is not None:
                company.eng_salary_p50 = parsed["eng_salary_p50"]
                fields_updated.append("eng_salary_p50")
            if parsed.get("eng_salary_p75") is not None:
                company.eng_salary_p75 = parsed["eng_salary_p75"]
                fields_updated.append("eng_salary_p75")
            if parsed.get("equity_typical") is not None:
                company.equity_typical = parsed["equity_typical"]
                fields_updated.append("equity_typical")
            if parsed.get("bonus_typical") is not None:
                company.bonus_typical = parsed["bonus_typical"]
                fields_updated.append("bonus_typical")

            elapsed_ms = int((time.monotonic() - start) * 1000)
            logger.info(
                "Levels.fyi: enriched %r — p50=%s, fields=%r",
                company.name,
                company.eng_salary_p50,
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
                "Levels.fyi: enrichment failed for %r: %s",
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

    def _call_api(self, company_name: str, raw: dict) -> dict | None:
        """
        Call the Levels.fyi internal benchmarks API.

        Tries without a country param first (may return global/default data for
        non-US companies), then falls back to country=US. Returns the parsed JSON
        response dict, or None if neither strategy yields usable salary data.
        """
        base_params = {
            "company": company_name,
            "jobTitle": "Software Engineer",
        }
        raw["api_url"] = _PRIMARY_API_URL

        strategies: list[tuple[str, dict]] = [
            ("no_country", {}),
            ("country_US", {"country": "US"}),
        ]

        for strategy, extra_params in strategies:
            params = {**base_params, **extra_params}
            raw["api_params"] = params
            raw["api_strategy"] = strategy

            try:
                response = self._get(_PRIMARY_API_URL, params=params)
                data = self._extract_json(response)
                if data is not None and self._has_salary_data(data):
                    raw["api_response_keys"] = (
                        list(data.keys()) if isinstance(data, dict)
                        else type(data).__name__
                    )
                    raw["api_strategy_matched"] = strategy
                    return data
            except httpx.HTTPStatusError as exc:
                if exc.response.status_code == 404:
                    logger.warning(
                        "Levels.fyi API returned 404 — endpoint may have changed. "
                        "Re-discover via browser devtools on levels.fyi/company/<name>/. "
                        "Update _PRIMARY_API_URL in levels.py.",
                        extra={"phase": "enrichment", "action": "endpoint_changed"},
                    )
                    return None
                # Other HTTP errors — try next strategy
                continue

        return None

    @staticmethod
    def _has_salary_data(data: Any) -> bool:
        """Return True if *data* contains recognisable salary keys with values."""
        if not isinstance(data, dict):
            return False
        # Format 1: flat percentile keys
        if any(data.get(k) is not None for k in ("p50", "p25", "p75", "median")):
            return True
        # Format 2: array of percentile objects
        if isinstance(data.get("salaries"), list) and data["salaries"]:
            return True
        # Format 3: nested data object
        nested = data.get("data")
        if isinstance(nested, dict) and any(
            nested.get(k) is not None for k in ("p50", "p25", "p75", "median")
        ):
            return True
        return False

    def _scrape_fallback(self, company_name: str, raw: dict) -> dict | None:
        """
        Fallback: fetch the Levels.fyi company page and extract salary data from HTML.

        Returns a minimal dict with salary keys, or None if extraction fails.
        """
        slug = self._company_name_to_slug(company_name)
        url = _FALLBACK_URL_TEMPLATE.format(slug=slug)
        raw["fallback_url"] = url

        try:
            response = self._get(url)
            html = response.text
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return None
            raise

        return self._parse_html_salary(html)

    def _parse_salary_data(self, data: Any) -> dict:
        """
        Extract salary percentiles and compensation components from API response.

        Handles multiple known response formats:
          Format 1: {"p25": ..., "p50": ..., "p75": ..., "equity": ..., "bonus": ...}
          Format 2: {"salaries": [{"percentile": 50, "totalComp": ...}, ...]}
          Format 3: {"data": {"baseSalary": ..., "stockComp": ..., "bonus": ...}}
        """
        result: dict = {}

        if not isinstance(data, dict):
            return result

        # Format 1: flat percentile keys
        if "p50" in data or "median" in data:
            p50 = data.get("p50") or data.get("median")
            p25 = data.get("p25")
            p75 = data.get("p75")
            if p50 is not None:
                result["eng_salary_p50"] = self._parse_salary_int(p50)
            if p25 is not None:
                result["eng_salary_p25"] = self._parse_salary_int(p25)
            if p75 is not None:
                result["eng_salary_p75"] = self._parse_salary_int(p75)

        # Format 2: array of percentile objects
        elif "salaries" in data and isinstance(data["salaries"], list):
            for entry in data["salaries"]:
                pct = entry.get("percentile")
                tc = entry.get("totalComp") or entry.get("total")
                if pct == 25 and tc is not None:
                    result["eng_salary_p25"] = self._parse_salary_int(tc)
                elif pct == 50 and tc is not None:
                    result["eng_salary_p50"] = self._parse_salary_int(tc)
                elif pct == 75 and tc is not None:
                    result["eng_salary_p75"] = self._parse_salary_int(tc)

        # Format 3: nested data object
        elif "data" in data and isinstance(data["data"], dict):
            return self._parse_salary_data(data["data"])

        # Equity and bonus
        equity = (
            data.get("equity")
            or data.get("stockComp")
            or data.get("stock")
            or data.get("equityComp")
        )
        bonus = (
            data.get("bonus")
            or data.get("bonusComp")
        )

        if equity is not None:
            result["equity_typical"] = self._format_comp_string(equity)
        if bonus is not None:
            result["bonus_typical"] = self._format_comp_string(bonus)

        return result

    def _parse_html_salary(self, html: str) -> dict | None:
        """Extract salary data from Levels.fyi company page HTML."""
        result: dict = {}

        # Look for JSON data embedded in script tags (common React pattern)
        for script_match in re.finditer(
            r'<script[^>]*>(.*?)</script>', html, re.DOTALL
        ):
            content = script_match.group(1)
            # Look for salary-related JSON
            json_match = re.search(r'"p50"\s*:\s*(\d+)', content)
            if json_match:
                try:
                    import json as _json
                    # Try to extract the surrounding JSON object
                    start = max(0, json_match.start() - 200)
                    end = min(len(content), json_match.end() + 200)
                    snippet = content[start:end]
                    # Extract individual values with regex as fallback
                    for key, pattern in [
                        ("p25", r'"p25"\s*:\s*(\d+)'),
                        ("p50", r'"p50"\s*:\s*(\d+)'),
                        ("p75", r'"p75"\s*:\s*(\d+)'),
                    ]:
                        m = re.search(pattern, content)
                        if m:
                            result[f"eng_salary_{key}"] = int(m.group(1))
                except Exception:
                    pass

        return result if result else None

    def _company_name_to_slug(self, name: str) -> str:
        """
        Convert a company name to the URL slug format used by Levels.fyi.

        Examples:
            "Stripe"     → "stripe"
            "Two Sigma"  → "two-sigma"
            "Google LLC" → "google-llc"
        """
        slug = name.lower().strip()
        slug = re.sub(r"[^\w\s-]", "", slug)  # remove special chars except hyphens
        slug = re.sub(r"\s+", "-", slug)       # spaces to hyphens
        slug = re.sub(r"-+", "-", slug)         # collapse multiple hyphens
        return slug

    def _parse_salary_int(self, value: Any) -> int | None:
        """Parse a salary value to int, handling strings like "$200,000" or 200000."""
        if value is None:
            return None
        try:
            if isinstance(value, (int, float)):
                return int(value)
            cleaned = str(value).replace(",", "").replace("$", "").strip()
            # Handle "200k" format
            if cleaned.lower().endswith("k"):
                return int(float(cleaned[:-1]) * 1000)
            return int(float(cleaned))
        except (ValueError, TypeError):
            return None

    def _format_comp_string(self, value: Any) -> str | None:
        """Format a compensation component as a human-readable string."""
        if value is None:
            return None
        int_val = self._parse_salary_int(value)
        if int_val is not None:
            return f"${int_val:,}"
        return str(value)
