"""
Discovery orchestrator — Phase 2.3 / Phase 2.3b.

Coordinates the full discovery pipeline across all enabled adapters:
  1. Load enabled adapters from registry
  2. Fetch from all primary adapters concurrently (ThreadPoolExecutor)
  3. Handle primary results sequentially (single DB writer)
  4. Fetch from all secondary adapters concurrently (board tokens now in DB)
  5. Handle secondary results sequentially
  6. Aggregate HandlerResult statistics into a DiscoverySummary
  7. Isolate adapter-level failures — one failing adapter does not stop others

Knows nothing about individual sources or storage — it delegates entirely to
BaseDiscoveryAdapter (fetch) and DiscoveryHandler (process).
"""

from __future__ import annotations

import concurrent.futures
import logging
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field

import envoy.discovery.adapters  # noqa: F401 — triggers all @register decorators

from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.base import BaseDiscoveryAdapter, get_enabled_adapters
from envoy.discovery.handler import DiscoveryHandler
from envoy.utils.rate_limiter import RateLimiter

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
        self._rate_limiter = RateLimiter(
            getattr(getattr(config, "limits", None), "board_rate_limits", {}) or {}
        )

    def run(self, limit: int | None = None) -> DiscoverySummary:
        """Run discovery and return an aggregated summary.

        Execution order:
          Pass 1a — non-browser primary adapters fetch concurrently (network I/O in parallel).
          Pass 1b — browser primary adapters fetch serially (shared Chrome, no cross-thread races).
          Pass 2  — all primary results handled sequentially (single DB writer;
                    also writes board tokens enabling secondaries).
          Pass 3a — non-browser secondary adapters fetch concurrently.
          Pass 3b — browser secondary adapters fetch serially.
          Pass 4  — all secondary results handled sequentially.

        Args:
            limit: Stop after this many new jobs have been stored. None = unlimited.
        """
        summary = DiscoverySummary()
        max_workers = getattr(self._config.discovery, "max_workers", 4)
        primaries, secondaries = get_enabled_adapters(
            self._config, browser=self._browser, db=self._db, llm=None
        )

        # Browser-requiring adapters (e.g. Indeed, Upwork) share a single Chrome
        # instance via BrowserManager. Running them concurrently in different threads
        # creates separate asyncio event loops that race on the same Playwright objects,
        # causing spurious CDP reconnects and blank Chrome windows. Separate them out
        # and run them serially after the non-browser concurrent batch.
        browser_primaries = [a for a in primaries if getattr(a, "requires_browser", False)]
        non_browser_primaries = [a for a in primaries if not getattr(a, "requires_browser", False)]
        browser_secondaries = [a for a in secondaries if getattr(a, "requires_browser", False)]
        non_browser_secondaries = [a for a in secondaries if not getattr(a, "requires_browser", False)]

        logger.info(
            "Starting discovery: %d primary (%d browser), %d secondary (%d browser) adapter(s) "
            "(max_workers=%d, limit=%s)",
            len(primaries),
            len(browser_primaries),
            len(secondaries),
            len(browser_secondaries),
            max_workers,
            limit if limit is not None else "unlimited",
            extra={"phase": "discovery", "action": "start"},
        )

        # Pass 1a: fetch non-browser primaries concurrently
        primary_results = self._fetch_concurrent(non_browser_primaries, max_workers, summary)
        # Pass 1b: fetch browser primaries serially (avoid cross-thread Playwright races)
        primary_results += self._fetch_serial(browser_primaries, summary)

        # Pass 2: handle primary results sequentially
        for name, jobs, skip_enrichment in primary_results:
            if limit is not None and summary.new >= limit:
                logger.info(
                    "Limit of %d new jobs reached after primaries — stopping",
                    limit,
                    extra={"phase": "discovery", "action": "limit_reached"},
                )
                break
            if limit is not None:
                jobs = jobs[: limit - summary.new]
            summary.discovered += len(jobs)
            logger.debug(
                "Adapter %r returned %d job(s)",
                name,
                len(jobs),
                extra={"phase": "discovery", "action": "adapter_fetch"},
            )
            result = self._handler.process(jobs, source=name, skip_enrichment=skip_enrichment)
            self._merge(summary, result)
            from envoy.events import emit
            emit("adapter_complete", {
                "adapter": name,
                "fetched": len(jobs),
                "new": result.new,
                "duplicates": result.duplicates,
                "total_new": summary.new,
                "total_discovered": summary.discovered,
            })

        # Pass 3: fetch secondaries concurrently (board tokens now in DB)
        if limit is None or summary.new < limit:
            secondary_results = self._fetch_concurrent(non_browser_secondaries, max_workers, summary)
            secondary_results += self._fetch_serial(browser_secondaries, summary)

            # Pass 4: handle secondary results sequentially
            for name, jobs, skip_enrichment in secondary_results:
                if limit is not None and summary.new >= limit:
                    break
                if limit is not None:
                    jobs = jobs[: limit - summary.new]
                summary.discovered += len(jobs)
                logger.debug(
                    "Adapter %r returned %d job(s)",
                    name,
                    len(jobs),
                    extra={"phase": "discovery", "action": "adapter_fetch"},
                )
                result = self._handler.process(jobs, source=name, skip_enrichment=skip_enrichment)
                self._merge(summary, result)
                from envoy.events import emit
                emit("adapter_complete", {
                    "adapter": name,
                    "fetched": len(jobs),
                    "new": result.new,
                    "duplicates": result.duplicates,
                    "total_new": summary.new,
                    "total_discovered": summary.discovered,
                })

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

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _fetch_concurrent(
        self,
        adapters: list[BaseDiscoveryAdapter],
        max_workers: int,
        summary: DiscoverySummary,
    ) -> list[tuple[str, list, bool]]:
        """Fetch from all adapters concurrently. Returns (name, jobs, skip_enrichment) tuples.

        Exceptions are isolated per-adapter and recorded in summary.adapter_errors.
        """
        results: list[tuple[str, list, bool]] = []
        if not adapters:
            return results

        _ADAPTER_TIMEOUT = 360  # seconds — hard ceiling per adapter; Upwork can be slow
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            future_to_meta: dict = {}
            for adapter in adapters:
                # Skip adapters that are in a backoff period from a prior 429/503.
                if self._rate_limiter.is_backed_off(adapter.name):
                    logger.warning(
                        "Adapter %r is backed off from a prior rate-limit error — skipping",
                        adapter.name,
                        extra={
                            "phase": "discovery",
                            "action": "adapter_backed_off",
                            "adapter": adapter.name,
                        },
                    )
                    summary.adapter_errors[adapter.name] = "backed off (429/503 from prior run)"
                    continue
                # Respect per-board minimum interval — sleeps in the main thread so
                # adapter submissions are spaced out before they enter the pool.
                self._rate_limiter.wait_for(adapter.name)
                logger.info(
                    "Fetching from %s…",
                    adapter.name,
                    extra={"phase": "discovery", "action": "adapter_start", "adapter": adapter.name},
                )
                future_to_meta[pool.submit(adapter.fetch)] = (adapter.name, adapter.skip_enrichment)
            for future in as_completed(future_to_meta):
                name, skip_enrichment = future_to_meta[future]
                try:
                    jobs = future.result(timeout=_ADAPTER_TIMEOUT)
                    results.append((name, jobs, skip_enrichment))
                except concurrent.futures.TimeoutError:
                    logger.error(
                        "Adapter %r timed out after %ds — skipping",
                        name,
                        _ADAPTER_TIMEOUT,
                        extra={"phase": "discovery", "action": "adapter_timeout", "adapter": name},
                    )
                    summary.adapter_errors[name] = f"timeout after {_ADAPTER_TIMEOUT}s"
                except Exception as exc:
                    # Detect HTTP 429/503 and apply a run-level backoff so the adapter
                    # is skipped for subsequent cycles until the cooldown expires.
                    status = getattr(getattr(exc, "response", None), "status_code", None)
                    if status in (429, 503):
                        _backoff_s = 300.0  # 5-minute cooldown
                        logger.warning(
                            "Adapter %r received HTTP %s — backing off for %.0fs",
                            name,
                            status,
                            _backoff_s,
                            extra={
                                "phase": "discovery",
                                "action": "adapter_rate_limited",
                                "adapter": name,
                                "status": status,
                            },
                        )
                        self._rate_limiter.back_off(name, _backoff_s)
                    logger.error(
                        "Adapter %r raised an exception during fetch — skipping: %s",
                        name,
                        exc,
                        extra={"phase": "discovery", "action": "adapter_error"},
                    )
                    summary.adapter_errors[name] = str(exc)

        return results

    def _fetch_serial(
        self,
        adapters: list[BaseDiscoveryAdapter],
        summary: DiscoverySummary,
    ) -> list[tuple[str, list, bool]]:
        """Fetch from adapters one at a time (for browser-sharing adapters).

        Browser-using adapters must not run concurrently — they share a single
        Chrome instance via BrowserManager. Running them in separate threads
        creates multiple asyncio event loops that race on the same Playwright
        objects, causing spurious CDP reconnects and blank Chrome windows.
        """
        results: list[tuple[str, list, bool]] = []
        for adapter in adapters:
            if self._rate_limiter.is_backed_off(adapter.name):
                logger.warning(
                    "Adapter %r is backed off from a prior rate-limit error — skipping",
                    adapter.name,
                    extra={"phase": "discovery", "action": "adapter_backed_off", "adapter": adapter.name},
                )
                summary.adapter_errors[adapter.name] = "backed off (429/503 from prior run)"
                continue
            self._rate_limiter.wait_for(adapter.name)
            logger.info(
                "Fetching from %s… (serial/browser)",
                adapter.name,
                extra={"phase": "discovery", "action": "adapter_start", "adapter": adapter.name},
            )
            try:
                jobs = adapter.fetch()
                results.append((adapter.name, jobs, adapter.skip_enrichment))
            except Exception as exc:
                status = getattr(getattr(exc, "response", None), "status_code", None)
                if status in (429, 503):
                    _backoff_s = 300.0
                    logger.warning(
                        "Adapter %r received HTTP %s — backing off for %.0fs",
                        adapter.name, status, _backoff_s,
                        extra={"phase": "discovery", "action": "adapter_rate_limited",
                               "adapter": adapter.name, "status": status},
                    )
                    self._rate_limiter.back_off(adapter.name, _backoff_s)
                logger.error(
                    "Adapter %r raised an exception during fetch — skipping: %s",
                    adapter.name, exc,
                    extra={"phase": "discovery", "action": "adapter_error"},
                )
                summary.adapter_errors[adapter.name] = str(exc)
        return results

    def _merge(self, summary: DiscoverySummary, result) -> None:
        """Accumulate HandlerResult counts into the running summary."""
        summary.new += result.new
        summary.duplicates += result.duplicates
        summary.companies_created += result.companies_created
        summary.companies_updated += result.companies_updated
