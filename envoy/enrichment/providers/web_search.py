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
        }
    },
    "required": ["signals"],
}

_EXTRACTION_PROMPT = """\
You are a business intelligence analyst extracting structured signals about a company \
from news snippets.

Company under analysis: {company_name}

News results:
{snippets_text}

Extract ONLY material signals about {company_name} specifically (not competitors or \
unrelated companies with similar names). For each signal return:
- label: concise factual description (max 15 words)
- valence: "positive", "negative", or "neutral"
- severity: "high" (major business event), "medium" (notable development), "low" (minor mention)
- date: most specific date from the snippet (YYYY-MM or YYYY-MM-DD); use empty string if unknown
- confidence: 0.0–1.0 (how certain you are this signal is accurate and about {company_name})

Do NOT invent signals not directly supported by the snippets.
If a snippet is about a different company with a similar name, set confidence below 0.5 or omit.
Return {{"signals": []}} if no material signals are found.

Layoffs, funding rounds, executive departures, regulatory actions, acquisitions, and \
product launches are always material. Generic industry commentary is not.
"""


class WebSearchEnrichmentProvider(BaseEnrichmentProvider):
    """DuckDuckGo News + LLM signal extraction for company enrichment.

    A single DDGS session is created at construction time and reused across all
    ``enrich()`` calls in a batch run. Session reuse is the primary rate-limit
    mitigation — creating a new session per company dramatically increases
    the chance of hitting DDG's rate limiter.
    """

    name = "web_search"
    fields = ["risk_signals", "layoff_flag", "layoff_date", "headcount_trend", "funding_stage"]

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
            company.risk_signals = []
            elapsed_ms = int((time.monotonic() - start) * 1000)
            return EnrichmentResult(
                provider=self.name,
                company_id=company.id,
                success=True,
                fields_updated=["risk_signals"],
                duration_ms=elapsed_ms,
                raw={"query_type": "no_results", "company": company.name},
            )

        snippets = self._format_snippets(results)
        signals = self._extract_signals(company.name, snippets)
        company.risk_signals = signals

        fields_updated = ["risk_signals"]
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
                # Other transient errors (connection refused, decode error, etc.)
                # — retry with backoff before giving up.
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

    def _format_snippets(self, results: list[dict]) -> list[str]:
        """Format DDG results into numbered snippet strings for the LLM prompt."""
        snippets = []
        for i, r in enumerate(results[:_MAX_SNIPPETS], start=1):
            # news() results use "date"; text() results have no date
            date_str = r.get("date") or r.get("published") or "date unknown"
            title = (r.get("title") or "").strip()
            body = (r.get("body") or r.get("snippet") or "").strip()
            if title or body:
                snippets.append(f"{i}. [{date_str}] {title} — {body}")
        return snippets

    def _extract_signals(self, company_name: str, snippets: list[str]) -> list[dict]:
        """Run one LLM pass over snippets to extract structured signals."""
        snippets_text = "\n".join(snippets)
        prompt = _EXTRACTION_PROMPT.format(
            company_name=company_name,
            snippets_text=snippets_text,
        )
        try:
            result = self._llm.complete_structured(prompt=prompt, schema=_EXTRACTION_SCHEMA)
            raw_signals = result.get("signals", [])
            return [s for s in raw_signals if self._validate_signal(s)]
        except ValueError as exc:
            logger.warning(
                "LLM signal extraction failed for %r: %s",
                company_name, exc,
                extra={"phase": "enrichment", "action": "llm_extraction_failed"},
            )
            return []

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
