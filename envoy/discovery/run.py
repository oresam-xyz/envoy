"""
Discovery runner — Phase 2.3.

Thin entry point that wires together the DiscoveryHandler and
DiscoveryOrchestrator, then exposes a stable public interface for the
Phase 6 orchestrator and CLI callers.

Callable as a standalone CLI:
    python -m envoy.discovery.run

Or imported by the Phase 6 orchestrator:
    from envoy.discovery.run import run_discovery
"""

from __future__ import annotations

import argparse
import logging

from envoy.config import AppConfig, load_config
from envoy.database.migration import apply_migration
from envoy.database.tracker import DatabaseTracker, _DEFAULT_DB
from envoy.discovery.handler import DiscoveryHandler
from envoy.discovery.orchestrator import DiscoveryOrchestrator
from envoy.logging_setup import setup_logging

logger = logging.getLogger("envoy.discovery.run")


def run_discovery(config: AppConfig, db: DatabaseTracker, browser=None, limit: int | None = None) -> dict:
    """Run the discovery pipeline and return a summary dict.

    Returns:
        {
            "discovered":         int,  # total jobs returned by all adapters
            "new":                int,  # jobs inserted after dedup
            "duplicates":         int,  # jobs skipped by dedup
            "companies_created":  int,  # new company records created
            "companies_updated":  int,  # existing companies returned (stale/fresh)
            "errors":             int,  # adapters that raised exceptions
        }
    """
    handler = DiscoveryHandler(config, db)
    orchestrator = DiscoveryOrchestrator(config, db, handler, browser=browser)
    summary = orchestrator.run(limit=limit)
    return {
        "discovered": summary.discovered,
        "new": summary.new,
        "duplicates": summary.duplicates,
        "companies_created": summary.companies_created,
        "companies_updated": summary.companies_updated,
        "errors": len(summary.adapter_errors),
    }


def main() -> None:
    """CLI entry point: python -m envoy.discovery.run"""
    parser = argparse.ArgumentParser(description="Run job discovery")
    parser.add_argument(
        "--limit", type=int, default=None, metavar="N",
        help="Stop after N new jobs have been stored (default: unlimited)",
    )
    parser.add_argument(
        "--config", default="config.yaml",
        help="Path to config.yaml (default: config.yaml)",
    )
    args = parser.parse_args()

    setup_logging()
    config = load_config(args.config)
    db_path = _DEFAULT_DB
    DatabaseTracker(db_path).close()
    apply_migration(db_path)
    with DatabaseTracker(db_path) as db:
        run_discovery(config, db, limit=args.limit)


if __name__ == "__main__":
    main()
