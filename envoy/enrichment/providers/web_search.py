"""
Web search enrichment provider — Phase 2.2a.2.

Fires a single DuckDuckGo News query per company, extracts structured signals
from the top-10 snippets via one LLM pass, and stores them as ``risk_signals``
on the Company record.

This is the sole active enrichment provider for South African companies.
The legacy providers (Glassdoor, Layoffs.fyi, Levels.fyi) are kept dormant
because they return no data for the SA market.

Signal schema stored in ``company.risk_signals``:
    [
        {
            "label":      "CEO resigned amid board dispute",
            "valence":    "negative",          # positive | negative | neutral
            "severity":   "high",              # high | medium | low
            "date":       "2024-09",           # YYYY-MM or YYYY-MM-DD
            "confidence": 0.9                  # 0.0–1.0
        },
        ...
    ]

None  = provider never ran (don't penalise in scoring)
[]    = provider ran and found no material signals (neutral)
"""

from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime
from typing import TYPE_CHECKING

from envoy.enrichment.base import BaseEnrichmentProvider, EnrichmentResult

if TYPE_CHECKING:
    from envoy.discovery.schemas import Company
    from envoy.llm.client import LLMClient

logger = logging.getLogger("envoy.enrichment.providers.web_search")


def _merge_signals(
    existing: list[dict] | None,
    new_signals: list[dict],
    source: str,
) -> list[dict]:
    """Replace all signals from ``source`` with ``new_signals``; preserve others."""
    kept = [s for s in (existing or []) if s.get("source") != source]
    tagged = [{**s, "source": source} for s in new_signals]
    return kept + tagged


_MAX_RETRIES = 3
_RETRY_SLEEP = 3.0
_MAX_SNIPPETS = 10
_MAX_SIGNALS_IN_PROMPT = 5
_MIN_CONFIDENCE = 0.6      # signals below this are stored but excluded from LLM prompt
_MAPPING_CONFIDENCE = 0.8  # minimum confidence to map signal → existing Company field

_LAYOFF_KEYWORDS = frozenset([
    "layoff", "retrench", "redundan", "job cut", "job loss",
    "workforce reduction", "let go", "restructur",
])
_GROWTH_KEYWORDS = frozenset([
    "hiring", "expanding", "growing team", "new hires", "headcount growth",
])
_FREEZE_KEYWORDS = frozenset([
    "hiring freeze", "downsizing", "headcount reduction",
])
_FUNDING_KEYWORDS = {
    "seed round": "seed", "seed funding": "seed",
    "series a": "series_a", "series b": "series_b",
    "series c": "series_c", "series d": "series_c",
    "ipo": "public", "listed on": "public",
    "raised": None,  # generic — infer stage from context
}

_EXTRACTION_SCHEMA = {
    "type": "object",
    "properties": {
        "domain": {"type": ["string", "null"]},
        "domain_confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
        "signals": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label":      {"type": "string"},
                    "valence":    {"type": "string", "enum": ["positive", "negative", "neutral"]},
                    "severity":   {"type": "string", "enum": ["high", "medium", "low"]},
                    "date":       {"type": "string"},
                    "confidence": {"type": "number", "minimum": 0.0, "maximum": 1.0},
                },
                "required": ["label", "valence", "severity", "date", "confidence"],
            },
        },
    },
    "required": ["domain", "domain_confidence", "signals"],
}

_EXTRACTION_PROMPT = """\
You are a business intelligence analyst. Given web search results for a company, extract:
1. The company's official website domain
2. Material business signals from the snippets

Company under analysis: {company_name}

RAW RESULT URLS (extract the domain EXACTLY from one of these — never guess or infer):
{urls_text}

SNIPPET CONTENT:
{snippets_text}

DOMAIN EXTRACTION — step by step:
Step 1. Filter out aggregator/directory URLs: linkedin.com, wikipedia.org, github.com, \
glassdoor, indeed, crunchbase, dnb.com, clutch.co, g2.com, grokipedia.com, reddit.com, \
medium.com, youtube.com, instagram.com, facebook.com, twitter.com, pinterest.com, \
amazon.com, ebay.com, softwareadvice.com, getapp, capterra, webcatalog.io, \
welcometothejungle, himalayas.app, weworkremotely.com, remoteok.io, angel.co, \
wellfound.com, chromewebstore.google.com, gartner.com

Step 2. From the remaining URLs, pick the one whose hostname most closely matches \
the company name "{company_name}". The match may be a slug, abbreviation, or close \
variant (e.g. "welodata.ai" for "Welo Data", "crisp.chat" for "Crisp", \
"telusdigital.com" for "TELUS Digital", "a.team" for "A.Team").

Step 3. Strip scheme and www. prefix and any path. Return ONLY the hostname:
  "https://www.filestage.io/pricing/" → "filestage.io"
  "https://crisp.chat/en/" → "crisp.chat"
  "https://a.team/" → "a.team"

Step 4. Unusual TLDs (.io, .ai, .chat, .team, .computer, .co, .app, .so) ARE valid — \
copy them EXACTLY from the URL.

Step 5. If multiple non-aggregator URLs remain, prefer the shorter hostname that more \
directly represents the company (prefer root domain over subdomain).

Step 6. Only return null if ZERO non-aggregator URLs remain after filtering. \
If even one plausible match exists, return it (with lower confidence).

domain_confidence: 0.95 = unambiguous homepage; 0.80 = company subdomain or about page; \
0.65 = plausible but not certain; 0.0 = null only.

SIGNAL EXTRACTION:
Extract ONLY material events about {company_name} (not competitors or unrelated companies):
- label: concise factual description (max 15 words)
- valence: "positive" | "negative" | "neutral"
- severity: "high" (major business event) | "medium" (notable) | "low" (minor)
- date: YYYY-MM or YYYY-MM-DD; empty string if unknown
- confidence: 0.0–1.0

Do NOT invent signals not directly supported by the snippets.
Return {{"domain": null, "domain_confidence": 0.0, "signals": []}} if nothing material found.
Layoffs, funding rounds, executive departures, regulatory actions, acquisitions are material.

Return ONLY valid JSON, no markdown fences:
{{"domain": "<exact hostname or null>", "domain_confidence": <float>, "signals": [...]}}
"""


class WebSearchEnrichmentProvider(BaseEnrichmentProvider):
    """DuckDuckGo News + LLM signal extraction for company enrichment.

    A single DDGS session is created at construction time and reused across all
    ``enrich()`` calls in a batch run. Session reuse is the primary rate-limit
    mitigation — creating a new session per company dramatically increases
    the chance of hitting DDG's rate limiter.
    """

    name = "web_search"
    fields = ["domain", "risk_signals", "layoff_flag", "layoff_date", "headcount_trend", "funding_stage"]

    def __init__(self, llm: "LLMClient") -> None:
        from ddgs import DDGS
        self._llm = llm
        self._ddgs = DDGS(timeout=20)

    def requires_credentials(self) -> bool:
        return False

    def enrich(self, company: "Company") -> EnrichmentResult:
        start = time.monotonic()
        try:
            return self._enrich(company, start)
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - start) * 1000)
            logger.warning(
                "WebSearch unhandled error for %r: %s",
                company.name, exc,
                extra={"phase": "enrichment", "action": "provider_unhandled_error"},
            )
            return EnrichmentResult(
                provider=self.name,
                company_id=company.id,
                success=False,
                error=str(exc),
                duration_ms=elapsed_ms,
            )

    def _enrich(self, company: "Company", start: float) -> EnrichmentResult:
        # Guard: company names longer than 100 chars are almost certainly job
        # descriptions or marketing copy stored in the wrong field — skip them
        # rather than wasting a DDG query and LLM call on garbage data.
        if len(company.name) > 100:
            logger.debug(
                "Skipping enrichment for oversized company name (%d chars): %r…",
                len(company.name), company.name[:60],
                extra={"phase": "enrichment", "action": "name_too_long_skip"},
            )
            return EnrichmentResult(
                provider=self.name,
                company_id=company.id,
                success=False,
                error="company name too long — likely bad data",
                duration_ms=0,
            )

        results = self._fetch_news(company.name)

        if results is None:
            # Rate limit exhausted after all retries
            elapsed_ms = int((time.monotonic() - start) * 1000)
            return EnrichmentResult(
                provider=self.name,
                company_id=company.id,
                success=False,
                error="DDG rate limit exhausted after retries",
                duration_ms=elapsed_ms,
                raw={"company": company.name},
            )

        if not results:
            # Ran successfully but found nothing — mark as searched (not None)
            company.risk_signals = _merge_signals(company.risk_signals, [], "web_search")
            elapsed_ms = int((time.monotonic() - start) * 1000)
            return EnrichmentResult(
                provider=self.name,
                company_id=company.id,
                success=True,
                fields_updated=["risk_signals"],
                duration_ms=elapsed_ms,
                raw={"query_type": "no_results", "company": company.name},
            )

        # News results contain article URLs (not company website URLs) — for domain
        # extraction we also need text search results which surface the company's own
        # site. Fetch text results separately only when the domain isn't already known.
        url_source = results  # may be news or text depending on _fetch_news path
        if not company.domain and all("href" not in r for r in results):
            # results are news dicts (have "url", not "href") — get text results for URLs
            text_results = self._fetch_text_for_urls(company.name)
            if text_results:
                url_source = text_results

        urls, snippets = self._format_snippets_split(results, url_source)
        signals, domain, domain_confidence = self._extract_signals(company.name, urls, snippets)
        company.risk_signals = _merge_signals(company.risk_signals, signals, "web_search")

        fields_updated = ["risk_signals"]

        # Populate domain if not already set and LLM is confident
        if domain and not company.domain and domain_confidence >= 0.65:
            company.domain = domain
            fields_updated.append("domain")
            logger.debug(
                "Domain extracted for %r: %s (conf=%.2f)",
                company.name, domain, domain_confidence,
            )

        fields_updated += self._apply_signal_mappings(company, signals)

        elapsed_ms = int((time.monotonic() - start) * 1000)
        logger.info(
            "WebSearch enriched %r: %d snippet(s), %d signal(s)",
            company.name, len(snippets), len(signals),
            extra={"phase": "enrichment", "action": "provider_ok"},
        )
        return EnrichmentResult(
            provider=self.name,
            company_id=company.id,
            success=True,
            fields_updated=fields_updated,
            duration_ms=elapsed_ms,
            raw={
                "snippets_used": len(snippets),
                "signals_extracted": len(signals),
                "company": company.name,
            },
        )

    def _fetch_news(self, company_name: str) -> list[dict] | None:
        """Fetch news results with rate-limit retry and text fallback.

        Returns:
            list[dict] — results (may be empty)
            None       — rate limit exhausted, caller should return failure
        """
        from ddgs.exceptions import RatelimitException, TimeoutException

        query = f'"{company_name}" South Africa'

        for attempt in range(_MAX_RETRIES):
            try:
                results = list(self._ddgs.news(
                    query,
                    region="za-en",
                    timelimit="y",
                    max_results=_MAX_SNIPPETS,
                ))
                if results:
                    return results

                # No news — try text fallback (captures website, LinkedIn, forums)
                text_results = list(self._ddgs.text(
                    query,
                    region="za-en",
                    timelimit="y",
                    max_results=_MAX_SNIPPETS,
                ))
                return text_results  # may be empty list

            except RatelimitException:
                if attempt < _MAX_RETRIES - 1:
                    logger.warning(
                        "DDG rate limit hit for %r (attempt %d/%d), sleeping %.0fs",
                        company_name, attempt + 1, _MAX_RETRIES, _RETRY_SLEEP,
                        extra={"phase": "enrichment", "action": "ddg_ratelimit"},
                    )
                    time.sleep(_RETRY_SLEEP)
                else:
                    logger.error(
                        "DDG rate limit exhausted for %r after %d attempts",
                        company_name, _MAX_RETRIES,
                        extra={"phase": "enrichment", "action": "ddg_ratelimit_exhausted"},
                    )
                    return None
            except TimeoutException:
                if attempt < _MAX_RETRIES - 1:
                    logger.debug(
                        "DDG timeout for %r (attempt %d/%d) — retrying",
                        company_name, attempt + 1, _MAX_RETRIES,
                        extra={"phase": "enrichment", "action": "ddg_timeout_retry"},
                    )
                    time.sleep(_RETRY_SLEEP)
                else:
                    logger.warning(
                        "DDG timeout for %r after %d attempts — giving up",
                        company_name, _MAX_RETRIES,
                        extra={"phase": "enrichment", "action": "ddg_timeout_exhausted"},
                    )
                    return []
            except Exception as exc:
                import httpx as _httpx
                exc_str = str(exc)
                # DDG raises Exception("No results found.") when the query legitimately
                # has no results — treat as empty, not an error worth warning about.
                if "no results" in exc_str.lower():
                    logger.debug(
                        "DDG no results for %r",
                        company_name,
                        extra={"phase": "enrichment", "action": "ddg_no_results"},
                    )
                    return []
                # Garbled response body — retrying won't help, bail immediately.
                if isinstance(exc, _httpx.DecodingError):
                    logger.debug(
                        "DDG decode error for %r — skipping enrichment",
                        company_name,
                        extra={"phase": "enrichment", "action": "ddg_decode_error"},
                    )
                    return []
                # Other transient errors (connection refused, etc.) — retry with backoff.
                if attempt < _MAX_RETRIES - 1:
                    logger.debug(
                        "DDG transient error for %r (attempt %d/%d): %s — retrying",
                        company_name, attempt + 1, _MAX_RETRIES, exc,
                        extra={"phase": "enrichment", "action": "ddg_transient_retry"},
                    )
                    time.sleep(_RETRY_SLEEP)
                else:
                    logger.warning(
                        "DDG query failed for %r after %d attempts: %s",
                        company_name, _MAX_RETRIES, exc,
                        extra={"phase": "enrichment", "action": "ddg_error"},
                    )
                    return []

        return None

    def _fetch_text_for_urls(self, company_name: str) -> list[dict]:
        """Run a DDG text search to get company website URLs for domain extraction."""
        from ddgs.exceptions import RatelimitException, TimeoutException
        try:
            return list(self._ddgs.text(f'"{company_name}"', max_results=_MAX_SNIPPETS))
        except (RatelimitException, TimeoutException, Exception):
            return []

    def _format_snippets_split(
        self,
        content_results: list[dict],
        url_results: list[dict],
    ) -> tuple[list[str], list[str]]:
        """Format DDG results into separate URL and snippet lists for the LLM prompt.

        content_results: used for snippet text (may be news or text results)
        url_results: used for URL list (should be text results — contain "href")
        """
        urls: list[str] = []
        snippets: list[str] = []

        # URLs come from text results ("href" key)
        for i, r in enumerate(url_results[:_MAX_SNIPPETS], start=1):
            url = (r.get("href") or r.get("url") or "").strip()
            if url:
                urls.append(f"{i}. {url}")

        # Snippet content from content results
        for i, r in enumerate(content_results[:_MAX_SNIPPETS], start=1):
            date_str = r.get("date") or r.get("published") or ""
            title = (r.get("title") or "").strip()
            body = (r.get("body") or r.get("snippet") or "").strip()[:200]
            if title or body:
                prefix = f"[{date_str}] " if date_str else ""
                snippets.append(f"{i}. {prefix}{title} — {body}")

        return urls, snippets

    # Keep old name for backward compatibility within this class
    def _format_snippets(self, results: list[dict]) -> tuple[list[str], list[str]]:
        return self._format_snippets_split(results, results)

    def _extract_signals(
        self,
        company_name: str,
        urls: list[str],
        snippets: list[str],
    ) -> tuple[list[dict], str | None, float]:
        """Run one LLM pass to extract signals + domain. Returns (signals, domain, domain_confidence)."""
        prompt = _EXTRACTION_PROMPT.format(
            company_name=company_name,
            urls_text="\n".join(urls) or "(no URLs available)",
            snippets_text="\n".join(snippets) or "(no snippet content)",
        )
        try:
            result = self._llm.complete_structured(prompt=prompt, schema=_EXTRACTION_SCHEMA)
            raw_signals = result.get("signals", [])
            signals = [s for s in raw_signals if self._validate_signal(s)]
            domain = result.get("domain") or None
            domain_confidence = float(result.get("domain_confidence") or 0.0)
            if domain:
                # Normalise: strip scheme, www. prefix, trailing slash/path
                import re as _re
                domain = _re.sub(r"^https?://", "", domain.strip().lower())
                domain = domain.removeprefix("www.")
                domain = domain.split("/")[0].split("?")[0]
            return signals, domain, domain_confidence
        except ValueError as exc:
            logger.warning(
                "LLM extraction failed for %r: %s",
                company_name, exc,
                extra={"phase": "enrichment", "action": "llm_extraction_failed"},
            )
            return [], None, 0.0

    @staticmethod
    def _validate_signal(s: dict) -> bool:
        """Return True if the signal dict has all required valid fields."""
        return (
            isinstance(s.get("label"), str) and bool(s["label"].strip())
            and s.get("valence") in ("positive", "negative", "neutral")
            and s.get("severity") in ("high", "medium", "low")
            and isinstance(s.get("date"), str)
            and isinstance(s.get("confidence"), (int, float))
            and 0.0 <= float(s["confidence"]) <= 1.0
        )

    def _apply_signal_mappings(self, company: "Company", signals: list[dict]) -> list[str]:
        """Map high-confidence signals to existing Company fields.

        Only sets fields that are currently unset (None / UNKNOWN / False) and
        only when confidence >= _MAPPING_CONFIDENCE. This prevents noisy web data
        from overriding fields already populated by other means.
        """
        from envoy.discovery.schemas import HeadcountTrend

        fields_updated: list[str] = []

        for signal in signals:
            confidence = float(signal.get("confidence", 0.0))
            if confidence < _MAPPING_CONFIDENCE:
                continue

            label_lower = signal["label"].lower()
            valence = signal["valence"]

            # Layoff signal
            if (
                valence == "negative"
                and any(kw in label_lower for kw in _LAYOFF_KEYWORDS)
                and not company.layoff_flag
            ):
                company.layoff_flag = True
                fields_updated.append("layoff_flag")
                date_str = signal.get("date", "")
                if date_str and company.layoff_date is None:
                    parsed = _parse_signal_date(date_str)
                    if parsed:
                        company.layoff_date = parsed
                        fields_updated.append("layoff_date")

            # Headcount growing
            elif (
                valence == "positive"
                and any(kw in label_lower for kw in _GROWTH_KEYWORDS)
                and company.headcount_trend == HeadcountTrend.UNKNOWN
            ):
                company.headcount_trend = HeadcountTrend.GROWING
                fields_updated.append("headcount_trend")

            # Headcount shrinking
            elif (
                valence == "negative"
                and any(kw in label_lower for kw in _FREEZE_KEYWORDS)
                and company.headcount_trend == HeadcountTrend.UNKNOWN
            ):
                company.headcount_trend = HeadcountTrend.SHRINKING
                fields_updated.append("headcount_trend")

            # Funding stage
            elif company.funding_stage is None:
                for keyword, stage in _FUNDING_KEYWORDS.items():
                    if keyword in label_lower and stage is not None:
                        company.funding_stage = stage
                        fields_updated.append("funding_stage")
                        break

        # Deduplicate while preserving order
        return list(dict.fromkeys(fields_updated))


def _parse_signal_date(date_str: str) -> date | None:
    """Parse a signal date string into a date object, or return None."""
    if not date_str:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m", "%Y"):
        try:
            return datetime.strptime(date_str[:len(fmt)], fmt).date()
        except (ValueError, TypeError):
            continue
    return None
