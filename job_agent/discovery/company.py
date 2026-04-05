"""
Company resolution and enrichment stubs.

resolve_company() is the single entry point for turning a (company_name, domain)
pair into a persisted Company record. It handles cache lookup, TTL checks, and
new-record creation. Enrichment stubs are called on new records; their
implementations live in Phase 2.2.

Name normalisation strips legal suffixes and punctuation so that
"Stripe, Inc." and "Stripe" resolve to the same database record.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from job_agent.config import AppConfig
from job_agent.database.tracker import DatabaseTracker
from job_agent.discovery.schemas import Company

logger = logging.getLogger("job_agent.discovery.company")

LEGAL_SUFFIXES: frozenset[str] = frozenset(
    {
        "inc",
        "ltd",
        "llc",
        "corp",
        "co",
        "plc",
        "gmbh",
        "ag",
        "sa",
        "bv",
        "nv",
        "pty",
        "pbc",
        "limited",
        "incorporated",
        "corporation",
        "company",
        "holdings",
        "group",
    }
)


def normalise_company_name(name: str) -> str:
    """Lowercase, strip punctuation, and remove legal suffixes.

    Examples:
        "Stripe, Inc."  -> "stripe"
        "Acme Corp."    -> "acme"
        "Foo Bar LLC"   -> "foo bar"
        "OPENAI"        -> "openai"
        "Google, Inc."  -> "google"
    """
    name = name.lower()
    name = re.sub(r"[^\w\s]", " ", name)
    tokens = name.split()
    tokens = [t for t in tokens if t not in LEGAL_SUFFIXES]
    return " ".join(tokens).strip()


def resolve_company(
    db: DatabaseTracker,
    company_name: str,
    domain: str | None,
    config: AppConfig,
    skip_enrichment: bool = False,
) -> Company:
    """Resolve a company record from the database, creating one if needed.

    Lookup order:
    1. Domain match (preferred — most reliable)
    2. Normalised name match
    3. Create new record, trigger enrichment stubs

    TTL behaviour:
    - last_refreshed is None  → never enriched; return as-is (not treated as stale)
    - age <= TTL              → fresh; return as-is
    - age > TTL               → stale; return as-is, log WARNING (refresh is Phase 2.2)
    """
    # 1. Domain lookup
    if domain:
        row = db.get_company_by_domain(domain)
        if row:
            company = _row_to_company(row)
            return _check_ttl(company, config)

    # 2. Normalised name lookup
    normalised = normalise_company_name(company_name)
    row = db.get_company_by_normalised_name(normalised)
    if row:
        company = _row_to_company(row)
        return _check_ttl(company, config)

    # 3. Not found — create new record
    new_company = Company(name=company_name, domain=domain)
    company_data = new_company.model_dump(mode="json", exclude={"id"})
    company_data["normalised_name"] = normalised

    company_id = db.upsert_company(company_data)
    new_company = new_company.model_copy(update={"id": company_id})

    logger.info(
        "Created new company record: %s",
        company_name,
        extra={"phase": "discovery", "action": "company_created"},
    )

    # Trigger enrichment — Phase 2.2a: delegates to EnrichmentRunner
    if not skip_enrichment:
        _run_enrichment(new_company, config, db)

    return new_company


def _check_ttl(company: Company, config: AppConfig) -> Company:
    """Return the company, logging a warning if the cache is stale."""
    if company.last_refreshed is None:
        # Never enriched — not treated as stale
        return company

    ttl_days = config.discovery.company_cache_ttl_days
    age = datetime.now(timezone.utc) - company.last_refreshed
    if age > timedelta(days=ttl_days):
        logger.warning(
            "Company cache stale for %r (age=%s, ttl=%dd) — background refresh pending (Phase 2.2)",
            company.name,
            age,
            ttl_days,
            extra={"phase": "discovery", "action": "stale_company_cache"},
        )
    return company


def _row_to_company(row: object) -> Company:
    """Convert a sqlite3.Row to a Company model."""
    import json

    data = dict(row)  # type: ignore[call-overload]

    # Deserialise JSON array columns
    for key in ("aliases", "investors", "data_sources"):
        if isinstance(data.get(key), str):
            try:
                data[key] = json.loads(data[key])
            except (ValueError, TypeError):
                data[key] = []

    if isinstance(data.get("raw_json"), str):
        try:
            data["raw_json"] = json.loads(data["raw_json"])
        except (ValueError, TypeError):
            data["raw_json"] = {}

    # normalised_name is a DB-only column not on the model
    data.pop("normalised_name", None)

    # Convert bool integers from SQLite
    for key in ("layoff_flag", "blacklisted", "previously_applied"):
        if key in data and isinstance(data[key], int):
            data[key] = bool(data[key])

    # Parse datetime strings
    for key in ("last_refreshed",):
        if data.get(key) and isinstance(data[key], str):
            try:
                dt = datetime.fromisoformat(data[key])
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                data[key] = dt
            except ValueError:
                data[key] = None

    return Company(**data)


# ---------------------------------------------------------------------------
# Enrichment dispatcher — Phase 2.2a
# ---------------------------------------------------------------------------


def _run_enrichment(
    company: Company,
    config: AppConfig,
    db: "DatabaseTracker",
) -> None:
    """
    Trigger the EnrichmentRunner for a newly created company record.

    This replaces the individual enrich_*() stub calls from Phase 2.1.
    The runner checks which providers are available (enabled in config,
    credentials present) and runs them in order.

    After enrichment, the mutated company is persisted to the database so
    that last_refreshed and data_sources are saved.

    KNOWN LIMITATION: This call is synchronous and blocks the discovery
    pipeline thread. LinkedIn enrichment can add 10+ seconds per company.
    Phase 2.2b should move this to a background queue.
    """
    # Lazy import to keep discovery.company free of enrichment imports at module load.
    from job_agent.enrichment.runner import EnrichmentRunner

    runner = EnrichmentRunner(config)
    results = runner.enrich(company)

    # Persist enriched fields back to the database
    company_data = company.model_dump(mode="json", exclude={"id"})
    company_data["normalised_name"] = normalise_company_name(company.name)
    db.upsert_company(company_data)

    logger.info(
        "Enrichment complete for new company %r: %d provider(s) ran",
        company.name,
        len(results),
        extra={"phase": "enrichment", "action": "new_company_enriched"},
    )


# ---------------------------------------------------------------------------
# Enrichment stubs — preserved for backward compatibility
# Phase 2.2a: all delegation is handled by _run_enrichment() above.
# ---------------------------------------------------------------------------


def enrich_glassdoor(company: Company) -> None:
    """
    Scrape Glassdoor for rating, CEO approval, and review count.

    Phase 2.2a: implemented via GlassdoorProvider — called through _run_enrichment().
    Call EnrichmentRunner directly for on-demand single-provider enrichment.

    Fields populated:
        company.glassdoor_rating
        company.glassdoor_ceo_approval
        company.glassdoor_review_count
        company.interview_difficulty
        company.interview_experience
    """


def enrich_layoffs(company: Company) -> None:
    """
    Check layoffs.fyi for recent layoff events.

    Phase 2.2a: implemented via LayoffsFyiProvider — called through _run_enrichment().

    Fields populated:
        company.layoff_flag
        company.layoff_date
        company.layoff_size
    """


def enrich_crunchbase(company: Company) -> None:
    """TODO Phase 2.2b: Fetch funding data from Crunchbase API.

    Fields populated when implemented:
        company.funding_stage
        company.total_raised
        company.last_funding_date
        company.investors
        company.valuation_estimate
    """


def enrich_levels(company: Company) -> None:
    """
    Fetch engineering salary percentiles from levels.fyi.

    Phase 2.2a: implemented via LevelsFyiProvider — called through _run_enrichment().

    Fields populated:
        company.eng_salary_p25
        company.eng_salary_p50
        company.eng_salary_p75
        company.equity_typical
        company.bonus_typical
    """


def enrich_blind(company: Company) -> None:
    """TODO Phase 2.2b: Scrape Blind for rating and sentiment summary.

    Fields populated when implemented:
        company.blind_rating
        company.blind_sentiment_summary
    """
