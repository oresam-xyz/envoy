"""
Discovery runner — Phase 2.3.

Thin entry point that wires together the DiscoveryHandler and
DiscoveryOrchestrator, then exposes a stable public interface for the
Phase 6 orchestrator and CLI callers.

Callable as a standalone CLI:
    python -m job_agent.discovery.run

Or imported by the Phase 6 orchestrator:
    from job_agent.discovery.run import run_discovery
"""

from __future__ import annotations

import logging

from job_agent.config import AppConfig, load_config
from job_agent.database.migration import apply_migration
from job_agent.database.tracker import DatabaseTracker, _DEFAULT_DB
from job_agent.discovery.handler import DiscoveryHandler
from job_agent.discovery.orchestrator import DiscoveryOrchestrator
from job_agent.logging_setup import setup_logging

logger = logging.getLogger("job_agent.discovery.run")


def run_discovery(config: AppConfig, db: DatabaseTracker) -> dict:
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
    orchestrator = DiscoveryOrchestrator(config, db, handler)
    summary = orchestrator.run()
    return {
        "discovered": summary.discovered,
        "new": summary.new,
        "duplicates": summary.duplicates,
        "companies_created": summary.companies_created,
        "companies_updated": summary.companies_updated,
        "errors": len(summary.adapter_errors),
    }


def main() -> None:
    """CLI entry point: python -m job_agent.discovery.run"""
    setup_logging()
    config = load_config()
    db_path = _DEFAULT_DB
    # Ensure Phase 1 tables exist before applying Phase 2.1 migration
    DatabaseTracker(db_path).close()
    apply_migration(db_path)
    with DatabaseTracker(db_path) as db:
        run_discovery(config, db)


if __name__ == "__main__":
    main()
