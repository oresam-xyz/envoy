"""
Discovery runner — Phase 2.1.

Orchestrates the full discovery pipeline:
1. Load config and open database
2. Run schema migration
3. Load enabled adapters from registry
4. For each adapter: fetch jobs, deduplicate, resolve company, persist
5. Log summary

Callable as a standalone CLI:
    python -m job_agent.discovery.run

Or imported by the Phase 6 orchestrator:
    from job_agent.discovery.run import run_discovery
"""

from __future__ import annotations

import logging

import job_agent.discovery.adapters  # noqa: F401 — triggers all @register decorators

from job_agent.config import AppConfig, load_config
from job_agent.database.migration import apply_migration
from job_agent.database.tracker import DatabaseTracker, _DEFAULT_DB
from job_agent.discovery.base import get_enabled_adapters
from job_agent.discovery.company import resolve_company
from job_agent.discovery.dedup import compute_dedup_hash, is_duplicate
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
    summary = {
        "discovered": 0,
        "new": 0,
        "duplicates": 0,
        "companies_created": 0,
        "companies_updated": 0,
        "errors": 0,
    }

    adapters = get_enabled_adapters(config)
    logger.info(
        "Starting discovery with %d adapter(s)",
        len(adapters),
        extra={"phase": "discovery", "action": "start"},
    )

    for adapter in adapters:
        try:
            jobs = adapter.fetch()
        except Exception:
            logger.exception(
                "Adapter %r raised an exception during fetch — skipping",
                adapter.name,
                extra={"phase": "discovery", "action": "adapter_error"},
            )
            summary["errors"] += 1
            continue

        summary["discovered"] += len(jobs)
        logger.debug(
            "Adapter %r returned %d job(s)",
            adapter.name,
            len(jobs),
            extra={"phase": "discovery", "action": "adapter_fetch"},
        )

        for job in jobs:
            dedup_hash = compute_dedup_hash(job.company_name, job.title, job.apply_url)

            if is_duplicate(db, dedup_hash):
                summary["duplicates"] += 1
                logger.debug(
                    "Duplicate job skipped: %s @ %s",
                    job.title,
                    job.company_name,
                    extra={"phase": "discovery", "action": "dedup_skip"},
                )
                continue

            # Resolve or create the company record
            company = resolve_company(db, job.company_name, job.company_domain, config)
            if company.last_refreshed is None and company.id is not None:
                # Proxy for a newly created record (last_refreshed only set after enrichment)
                summary["companies_created"] += 1
            else:
                summary["companies_updated"] += 1

            # Persist the job
            job_id = db.upsert_job(
                source=job.source,
                external_id=job.external_id,
                title=job.title,
                company=job.company_name,
                location=job.location,
                url=job.url,
                apply_url=job.apply_url,
                salary_min=job.salary_min,
                salary_max=job.salary_max,
                description=job.description,
                raw_json=job.raw,
            )
            db.update_job_dedup_hash(job_id, dedup_hash, company.id)
            summary["new"] += 1

    logger.info(
        "Discovery complete: %d discovered, %d new, %d duplicates, "
        "%d companies created, %d companies updated, %d errors",
        summary["discovered"],
        summary["new"],
        summary["duplicates"],
        summary["companies_created"],
        summary["companies_updated"],
        summary["errors"],
        extra={"phase": "discovery", "action": "complete", **summary},
    )
    return summary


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
