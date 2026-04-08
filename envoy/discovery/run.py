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


def _ensure_search_terms(config: AppConfig, db: DatabaseTracker) -> None:
    """Auto-generate profile.roles from the LLM if the profile exists but has no terms.

    Called once at the top of run_discovery() before adapters are instantiated.
    No-ops if the profile already has roles or if there is insufficient context
    to generate them (no role_description and no resume structured data).
    """
    from envoy.candidate.profile import load_profile, save_profile
    profile = load_profile(db)
    if profile is None or profile.roles:
        return  # no profile yet, or terms already exist
    if not (profile.role_description or db.load_resume_structured()):
        logger.warning(
            "Profile has no search terms and no role_description/resume to generate from "
            "— add a role_description via the dashboard or run resume extraction first",
            extra={"phase": "discovery", "action": "search_terms_missing"},
        )
        return
    try:
        from envoy.candidate.search_terms import generate_search_terms
        from envoy.llm.client import LLMClient
        llm = LLMClient(config.llm.base_url, config.llm.model)
        resume_structured = db.load_resume_structured()
        terms = generate_search_terms(
            role_description=profile.role_description or "",
            resume_structured=resume_structured,
            portfolio_items=[],
            profile=profile,
            llm=llm,
        )
        if terms:
            profile.roles = terms
            save_profile(db, profile)
            logger.info(
                "Auto-generated %d search terms from profile: %s",
                len(terms), terms,
                extra={"phase": "discovery", "action": "search_terms_generated"},
            )
    except Exception as exc:
        logger.warning(
            "Failed to auto-generate search terms: %s — set profile.roles manually via the dashboard",
            exc,
            extra={"phase": "discovery", "action": "search_terms_error"},
        )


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
    _ensure_search_terms(config, db)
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
    parser.add_argument(
        "--rescore", action="store_true",
        help="After discovery, force re-score all existing jobs regardless of TTL or candidate hash",
    )
    args = parser.parse_args()

    setup_logging()
    config = load_config(args.config)
    db_path = _DEFAULT_DB
    DatabaseTracker(db_path).close()
    apply_migration(db_path)
    with DatabaseTracker(db_path) as db:
        run_discovery(config, db, limit=args.limit)
        if args.rescore:
            from envoy.scoring.rescore import rescore_stale
            result = rescore_stale(config, db, force=True)
            logger.info("rescore: %s", result)


if __name__ == "__main__":
    main()
