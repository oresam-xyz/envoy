"""
Enrichment runner — orchestrates providers against a Company record.

Usage (single company):
    from envoy.enrichment import EnrichmentRunner
    from envoy.config import load_config

    config = load_config()
    runner = EnrichmentRunner(config)
    results = runner.enrich(company)
    # runner mutates company in place — persist changes:
    db.upsert_company(company.model_dump(mode="json", exclude={"id"}))

Usage (batch):
    results_by_id = runner.enrich_batch([company_a, company_b, ...])

The runner:
  1. Checks which providers are available (credentials present, enabled in config)
  2. Runs each available provider in order (cheapest/no-auth first)
  3. Catches ALL provider exceptions — one failure never blocks the others
  4. Calls _finalise() to set last_refreshed and update data_sources
  5. Returns list[EnrichmentResult] for the caller to inspect/log

IMPORTANT: The runner does NOT persist the Company to the database. The caller
is responsible for calling db.upsert_company(...) after enrichment completes.

KNOWN LIMITATION: The runner is synchronous. LinkedIn's 2-5s rate-limit delay
means single-company enrichment can block for 10+ seconds when LinkedIn is
enabled. Phase 2.2b should move this to an async or thread-pool runner.
"""

from __future__ import annotations

import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING

from envoy.enrichment.base import BaseEnrichmentProvider, EnrichmentResult

if TYPE_CHECKING:
    from envoy.config import AppConfig
    from envoy.credentials.store import CredentialsStore
    from envoy.discovery.schemas import Company

logger = logging.getLogger("envoy.enrichment.runner")


class EnrichmentRunner:
    """
    Orchestrates enrichment providers against Company records.

    """

    def __init__(
        self,
        config: "AppConfig",
        credentials: "CredentialsStore | None" = None,
    ) -> None:
        self._config = config
        if credentials is None:
            from envoy.credentials.store import CredentialsStore as _CS
            credentials = _CS()
        self._creds = credentials
        self._providers: list[BaseEnrichmentProvider] = self._build_providers()

    def _build_providers(self) -> list[BaseEnrichmentProvider]:
        """Instantiate active enrichment providers.

        """
        cfg = self._config.enrichment.providers
        providers: list[BaseEnrichmentProvider] = []

        if cfg.web_search:
            from envoy.enrichment.providers.web_search import WebSearchEnrichmentProvider
            from envoy.llm.client import LLMClient
            llm = LLMClient(
                base_url=self._config.llm.base_url,
                model=self._config.llm.model,
            )
            providers.append(WebSearchEnrichmentProvider(llm))

        return providers

    def enrich(self, company: "Company") -> list[EnrichmentResult]:
        """
        Run all available providers against a single company.

        Mutates company in place. Sets company.last_refreshed and updates
        company.data_sources for every successful provider.

        Returns the full list of EnrichmentResult objects (one per provider
        that was run, including failures).
        """
        # Skip enrichment for known placeholder company names used when the real
        # client is hidden by the recruiter (e.g. EP Recruiter, Hire Resolve).
        # These names produce noisy DDG queries with zero useful signal.
        _PLACEHOLDER_NAMES = {"EP Recruiter", "Hire Resolve", "Upwork Client"}
        if company.name in _PLACEHOLDER_NAMES:
            logger.debug(
                "Skipping enrichment for placeholder company name %r",
                company.name,
                extra={"phase": "enrichment", "action": "placeholder_skip"},
            )
            return []

        results: list[EnrichmentResult] = []

        for provider in self._providers:
            if not provider.is_available():
                logger.debug(
                    "Provider %r unavailable (missing credentials?) — skipping",
                    provider.name,
                    extra={"phase": "enrichment", "action": "provider_skipped"},
                )
                continue

            result = self._run_provider(provider, company)
            results.append(result)

            logger.info(
                "Provider %r finished for %r: success=%s, fields=%r, duration_ms=%d",
                provider.name,
                company.name,
                result.success,
                result.fields_updated,
                result.duration_ms,
                extra={
                    "phase": "enrichment",
                    "action": "provider_ok" if result.success else "provider_error",
                    "provider": provider.name,
                    "company": company.name,
                },
            )

        self._finalise(company, results)
        return results

    def enrich_batch(
        self, companies: list["Company"]
    ) -> dict[int, list[EnrichmentResult]]:
        """
        Run enrichment for a list of companies.

        Returns a dict keyed by company.id (or index for companies without an id).
        Companies without an id use a negative index as the key.
        """
        results_by_id: dict[int, list[EnrichmentResult]] = {}
        for i, company in enumerate(companies):
            key = company.id if company.id is not None else -(i + 1)
            results_by_id[key] = self.enrich(company)
        return results_by_id

    def _run_provider(
        self, provider: BaseEnrichmentProvider, company: "Company"
    ) -> EnrichmentResult:
        """
        Run a single provider, catching ALL exceptions.

        Any unhandled exception from a provider is caught here and returned as
        EnrichmentResult(success=False). This is the safety net — providers
        should catch their own exceptions, but this guarantees isolation.
        """
        start = time.monotonic()
        try:
            return provider.enrich(company)
        except Exception as exc:
            elapsed_ms = int((time.monotonic() - start) * 1000)
            logger.exception(
                "Provider %r raised an unhandled exception for company %r",
                provider.name,
                company.name,
                extra={"phase": "enrichment", "action": "provider_unhandled_error"},
            )
            return EnrichmentResult(
                provider=provider.name,
                company_id=company.id,
                success=False,
                error=f"Unhandled exception: {exc}",
                duration_ms=elapsed_ms,
            )

    def _finalise(
        self, company: "Company", results: list[EnrichmentResult]
    ) -> None:
        """
        Update company metadata after all providers have run.

        Sets last_refreshed to now (UTC) and appends each successful provider's
        name to data_sources (deduped).
        """
        company.last_refreshed = datetime.now(timezone.utc)

        successful_providers = [r.provider for r in results if r.success]
        for provider_name in successful_providers:
            if provider_name not in company.data_sources:
                company.data_sources.append(provider_name)

        logger.info(
            "Enrichment complete for %r: %d/%d providers succeeded",
            company.name,
            len(successful_providers),
            len(results),
            extra={
                "phase": "enrichment",
                "action": "complete",
                "company": company.name,
                "providers_ok": successful_providers,
                "providers_total": len(results),
            },
        )
