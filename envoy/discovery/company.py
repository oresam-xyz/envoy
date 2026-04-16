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
from datetime import date, datetime, timedelta, timezone
from envoy.config import AppConfig
from envoy.database.tracker import DatabaseTracker
from envoy.discovery.schemas import Company

logger = logging.getLogger("envoy.discovery.company")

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
    - last_refreshed is None  → never enriched; treated as stale, re-enriched in-place
    - age <= TTL              → fresh; return as-is
    - age > TTL               → stale; re-enriched in-place before returning
    """
    # 0. Blank-name guard — recruiter aggregators (Hire Resolve, EP Recruiter) often
    #    produce jobs with no discoverable client company. A blank normalised name
    #    would create a useless row per job. Return an unsaved placeholder instead.
    normalised = normalise_company_name(company_name)
    if not normalised:
        logger.debug("Skipping DB record for blank company name (raw=%r)", company_name)
        return Company(name=company_name, domain=domain)

    # 1. Domain lookup
    if domain:
        row = db.get_company_by_domain(domain)
        if row:
            company = _row_to_company(row)
            return _check_ttl(company, config, db, skip_enrichment)

    # 2. Normalised name lookup
    row = db.get_company_by_normalised_name(normalised)
    if row:
        company = _row_to_company(row)
        return _check_ttl(company, config, db, skip_enrichment)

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


def _check_ttl(
    company: Company,
    config: AppConfig,
    db: "DatabaseTracker",
    skip_enrichment: bool = False,
) -> Company:
    """Re-enrich the company if its cache is stale or was never fetched.

    ``last_refreshed is None`` is treated as stale so companies that existed
    before the enrichment providers were enabled are backfilled automatically
    the next time they appear in a discovery run.
    """
    if _is_stale(company, config):
        reason = "never enriched" if company.last_refreshed is None else "TTL expired"
        logger.info(
            "Company %r cache stale (%s) — re-enriching",
            company.name,
            reason,
            extra={"phase": "enrichment", "action": "stale_company_refresh"},
        )
        if not skip_enrichment:
            _run_enrichment(company, config, db)
    return company


def _is_stale(company: Company, config: AppConfig) -> bool:
    """Return True if the company needs enrichment."""
    if company.last_refreshed is None:
        return True
    ttl_days = config.discovery.company_cache_ttl_days
    age = datetime.now(timezone.utc) - company.last_refreshed
    return age > timedelta(days=ttl_days)


def _row_to_company(row: object) -> Company:
    """Convert a sqlite3.Row to a Company model."""
    import json

    data = dict(row)  # type: ignore[call-overload]

    # Deserialise JSON array columns
    for key in ("aliases", "investors", "data_sources"):
        val = data.get(key)
        if isinstance(val, str):
            try:
                data[key] = json.loads(val)
            except (ValueError, TypeError):
                data[key] = []
        elif not isinstance(val, list):
            # Covers NULL (None from SQLite) and any other unexpected type
            data[key] = []

    raw = data.get("raw_json")
    if isinstance(raw, str):
        try:
            data["raw_json"] = json.loads(raw)
        except (ValueError, TypeError):
            data["raw_json"] = {}
    elif not isinstance(raw, dict):
        data["raw_json"] = {}

    # risk_signals is stored as a JSON string (list[dict] | null)
    if isinstance(data.get("risk_signals"), str):
        try:
            data["risk_signals"] = json.loads(data["risk_signals"])
        except (ValueError, TypeError):
            data["risk_signals"] = None

    # normalised_name is a DB-only column not on the model
    data.pop("normalised_name", None)

    # Convert bool integers from SQLite
    for key in ("layoff_flag", "blacklisted", "previously_applied"):
        if key in data and isinstance(data[key], int):
            data[key] = bool(data[key])

    # Parse datetime strings
    for key in ("last_refreshed", "github_org_checked_at", "gitlab_org_checked_at"):
        if data.get(key) and isinstance(data[key], str):
            try:
                dt = datetime.fromisoformat(data[key])
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                data[key] = dt
            except ValueError:
                data[key] = None

    # Parse date-only fields — Pydantic accepts ISO strings but rejects non-ISO
    # formats (e.g. "Q3 2023"). Parse defensively so a bad value in the DB doesn't
    # crash the caller with a ValidationError.
    for key in ("last_funding_date", "layoff_date"):
        val = data.get(key)
        if isinstance(val, str):
            try:
                data[key] = date.fromisoformat(val[:10])
            except (ValueError, TypeError):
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
    from envoy.enrichment.runner import EnrichmentRunner

    runner = EnrichmentRunner(config)
    results = runner.enrich(company)

    # Persist enriched fields back to the database
    company_data = company.model_dump(mode="json", exclude={"id"})
    company_data["normalised_name"] = normalise_company_name(company.name)
    db.upsert_company(company_data)

    # Record each provider run in enrichment history
    if company.id is not None:
        for result in results:
            signals_found = None
            if result.success and isinstance(company.risk_signals, list):
                signals_found = len(company.risk_signals)
            db.log_enrichment_run(
                company_id=company.id,
                provider=result.provider,
                success=result.success,
                signals_found=signals_found,
                fields_updated=result.fields_updated or None,
                error=result.error,
                duration_ms=result.duration_ms,
            )

    logger.info(
        "Enrichment complete for company %r: %d provider(s) ran",
        company.name,
        len(results),
        extra={"phase": "enrichment", "action": "new_company_enriched"},
    )
