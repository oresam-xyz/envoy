"""
Discovery orchestrator — Phase 2.3.

Coordinates the full discovery pipeline across all enabled adapters:
  1. Load enabled adapters from registry
  2. For each adapter: call fetch(), pass results to the handler
  3. Aggregate HandlerResult statistics into a DiscoverySummary
  4. Isolate adapter-level failures — one failing adapter does not stop others
  5. Log a structured completion summary

Knows nothing about individual sources or storage — it delegates entirely to
BaseDiscoveryAdapter (fetch) and DiscoveryHandler (process).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

import envoy.discovery.adapters  # noqa: F401 — triggers all @register decorators

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, get_enabled_adapters
from envoy.discovery.handler import DiscoveryHandler

logger = logging.getLogger("envoy.discovery.orchestrator")


@dataclass
class DiscoverySummary:
    discovered: int = 0
    new: int = 0
    duplicates: int = 0
    companies_created: int = 0
    companies_updated: int = 0
    adapter_errors: dict[str, str] = field(default_factory=dict)


class DiscoveryOrchestrator:
    """Coordinate discovery across all enabled adapters."""

    def __init__(
        self,
        config: AppConfig,
        db: DatabaseTracker,
        handler: DiscoveryHandler,
        browser=None,
    ) -> None:
        self._config = config
        self._db = db
        self._handler = handler
        self._browser = browser

    def run(self) -> DiscoverySummary:
        """Run discovery and return an aggregated summary.

        Two-pass execution:
          Pass 1 — primary adapters fetch from external platforms and write
                   board tokens (Greenhouse/Lever slugs) to the DB.
          Pass 2 — secondary adapters read those board tokens and fetch the
                   full boards for companies discovered in pass 1.
        """
        summary = DiscoverySummary()
        primaries, secondaries = get_enabled_adapters(
            self._config, browser=self._browser, db=self._db
        )

        logger.info(
            "Starting discovery: %d primary, %d secondary adapter(s)",
            len(primaries),
            len(secondaries),
            extra={"phase": "discovery", "action": "start"},
        )

        for adapter in primaries:
            self._run_adapter(adapter, summary)

        for adapter in secondaries:
            self._run_adapter(adapter, summary)

        logger.info(
            "Discovery complete: %d discovered, %d new, %d duplicates, "
            "%d companies created, %d companies updated, %d errors",
            summary.discovered,
            summary.new,
            summary.duplicates,
            summary.companies_created,
            summary.companies_updated,
            len(summary.adapter_errors),
            extra={
                "phase": "discovery",
                "action": "complete",
                "discovered": summary.discovered,
                "new": summary.new,
                "duplicates": summary.duplicates,
                "companies_created": summary.companies_created,
                "companies_updated": summary.companies_updated,
                "errors": len(summary.adapter_errors),
            },
        )
        return summary

    def _run_adapter(self, adapter: "BaseDiscoveryAdapter", summary: DiscoverySummary) -> None:
        """Fetch from one adapter and merge results into summary."""
        try:
            jobs = adapter.fetch()
        except Exception as exc:
            logger.error(
                "Adapter %r raised an exception during fetch — skipping: %s",
                adapter.name,
                exc,
                extra={"phase": "discovery", "action": "adapter_error"},
            )
            summary.adapter_errors[adapter.name] = str(exc)
            return

        summary.discovered += len(jobs)
        logger.debug(
            "Adapter %r returned %d job(s)",
            adapter.name,
            len(jobs),
            extra={"phase": "discovery", "action": "adapter_fetch"},
        )

        result = self._handler.process(
            jobs, source=adapter.name, skip_enrichment=adapter.skip_enrichment
        )
        summary.new += result.new
        summary.duplicates += result.duplicates
        summary.companies_created += result.companies_created
        summary.companies_updated += result.companies_updated
