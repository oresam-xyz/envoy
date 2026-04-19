"""
GET  /api/settings
PUT  /api/settings
DELETE /api/settings/data/{category}   — candidate | applications | jobs | system | all
GET  /api/settings/backup              — SQLite snapshot download
"""

from __future__ import annotations

import os
import sqlite3
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from envoy.database.tracker import DatabaseTracker, _DEFAULT_DB
from envoy.config import load_config_from_db
from ..deps import get_db

router = APIRouter()

# Keys exposed by the dashboard settings UI (subset of all seeded settings)
_WEIGHT_KEYS = ("stability", "culture", "compensation", "funding", "salary", "recency", "remote", "interview_weight")
_CONTRACT_WEIGHT_KEYS = ("rate_vs_market", "contract_length_score", "extension_likelihood", "ir35_penalty", "client_type")
_SOURCE_KEYS = (
    "remotive", "hn_who_is_hiring", "greenhouse", "lever",
    "smartrecruiters", "careerjunction", "pnet", "executive_placements", "emerge", "hire_resolve",
    "jobspresso",
    "peopleperhour", "freelancer", "twine", "truelancer", "upwork",
    "jobicy", "working_nomads",
    "arc_dev",
    "indeed",
    "hitmarker",
)  # mock_board excluded — dev-only
# Sources whose dedicated ATS adapter has can_auto_submit = True — derived
# automatically from the adapters themselves via the source_name class attribute.
# Any source NOT in this set may still auto-apply incidentally (e.g. a lever.co job
# discovered via remotive), but it is not guaranteed — so the UI hides the override.
def _build_auto_submit_sources() -> frozenset[str]:
    import importlib, pkgutil
    import envoy.ats as _ats_pkg
    from envoy.ats.base import ATSAdapter

    sources: set[str] = set()
    for _finder, mod_name, _ispkg in pkgutil.iter_modules(_ats_pkg.__path__, _ats_pkg.__name__ + "."):
        try:
            mod = importlib.import_module(mod_name)
        except Exception:
            continue
        for _name in dir(mod):
            obj = getattr(mod, _name)
            try:
                if (
                    isinstance(obj, type)
                    and issubclass(obj, ATSAdapter)
                    and obj is not ATSAdapter
                    and getattr(obj, "can_auto_submit", False)
                    and getattr(obj, "source_name", None)
                ):
                    sources.add(obj.source_name)
            except Exception:
                pass
    return frozenset(sources)

_AUTO_SUBMIT_SOURCES = _build_auto_submit_sources()
_ALERT_ADAPTER_KEYS = ("careerjunction_alert", "executiveplacements_alert", "fiverr_alert", "freelancer_alert", "twine_alert", "generic_alert")


def _read_settings(db: DatabaseTracker) -> dict:
    """Build the structured settings object from the flat DB dict."""
    flat = db.get_settings()

    def get(key: str, default=None):
        return flat.get(key, default)

    return {
        "scoring": {
            "company_job_blend": get("scoring.company_job_blend", 0.5),
            "source_auto_disable": get("scoring.source_auto_disable", False),
            "weights": {
                "stability":    get("scoring.weights.stability",    0.35),
                "culture":      get("scoring.weights.culture",      0.35),
                "compensation": get("scoring.weights.compensation",  0.20),
                "funding":      get("scoring.weights.funding",      0.10),
                "salary":       get("scoring.weights.salary",       0.40),
                "recency":      get("scoring.weights.recency",      0.35),
                "remote":       get("scoring.weights.remote",       0.25),
                "rate_vs_market":        get("scoring.weights.rate_vs_market",        0.40),
                "contract_length_score": get("scoring.weights.contract_length_score", 0.20),
                "extension_likelihood":  get("scoring.weights.extension_likelihood",  0.20),
                "ir35_penalty":          get("scoring.weights.ir35_penalty",          0.15),
                "client_type":           get("scoring.weights.client_type",           0.05),
                "interview_weight":      get("scoring.weights.interview_weight",      0.70),
            },
        },
        "limits": {
            "max_applications_per_day":   get("limits.max_applications_per_day", 20),
            "min_match_score":            get("limits.min_match_score", 0.6),
            "max_per_company":            get("limits.max_per_company", 1),
            "submission_delay_min_seconds": get("limits.submission_delay_min_seconds", 45),
            "submission_delay_max_seconds": get("limits.submission_delay_max_seconds", 90),
            "auto_submit_enabled":          get("limits.auto_submit_enabled", False),
        },
        "application": {
            "referral_source": get("application.referral_source", ""),
        },
        "discovery": {
            "sources": {k: get(f"discovery.sources.{k}", False) for k in _SOURCE_KEYS},
            "source_overrides": {
                k: {
                    "auto_submit": get(f"discovery.sources.{k}.auto_submit"),  # None = inherit global
                    "min_score":   get(f"discovery.sources.{k}.min_score"),
                }
                for k in _SOURCE_KEYS
            },
            # Sources with a dedicated can_auto_submit ATS adapter — used by the UI
            # to decide whether to render the per-source auto-apply override control.
            "auto_submit_sources": sorted(_AUTO_SUBMIT_SOURCES),
        },
        "email": {
            "alert_adapters": {k: get(f"email.alert_adapters.{k}", True) for k in _ALERT_ADAPTER_KEYS},
            "classifier": {
                "confidence_threshold": get("email.classifier.confidence_threshold", 0.7),
                "llm_fallback":         get("email.classifier.llm_fallback", True),
            },
        },
        "github_monitor": {
            "enabled":      get("github_monitor.enabled",      False),
            "seed_enabled": get("github_monitor.seed_enabled", True),
        },
        "gitlab_monitor": {
            "enabled": get("gitlab_monitor.enabled", False),
        },
        "outreach": {
            "enabled": get("outreach.enabled", False),
            "collaboration_enabled": get("outreach.collaboration_enabled", False),
        },
        "llm": {
            "business_hours_suppress":      get("llm.business_hours_suppress",      True),
            "business_hours_start":         get("llm.business_hours_start",         8),
            "business_hours_end":           get("llm.business_hours_end",           18),
            "business_hours_weekdays_only": get("llm.business_hours_weekdays_only", True),
        },
    }


def _validate_settings(body: dict) -> list[str]:
    """Return a list of validation error messages. Empty list = valid."""
    errors: list[str] = []

    scoring = body.get("scoring", {})
    weights = scoring.get("weights", {})
    for key in (*_WEIGHT_KEYS, *_CONTRACT_WEIGHT_KEYS):
        if key in weights:
            val = weights[key]
            if not isinstance(val, (int, float)) or not (0.0 <= val <= 1.0):
                errors.append(f"scoring.weights.{key} must be between 0.0 and 1.0")

    if "company_job_blend" in scoring:
        val = scoring["company_job_blend"]
        if not isinstance(val, (int, float)) or not (0.0 <= val <= 1.0):
            errors.append("scoring.company_job_blend must be between 0.0 and 1.0")

    if "source_auto_disable" in scoring:
        if not isinstance(scoring["source_auto_disable"], bool):
            errors.append("scoring.source_auto_disable must be a boolean")

    limits = body.get("limits", {})
    if "min_match_score" in limits:
        val = limits["min_match_score"]
        if not isinstance(val, (int, float)) or not (0.0 <= val <= 1.0):
            errors.append("limits.min_match_score must be between 0.0 and 1.0")
    if "max_applications_per_day" in limits:
        val = limits["max_applications_per_day"]
        if not isinstance(val, int) or not (0 <= val <= 500):
            errors.append("limits.max_applications_per_day must be an integer between 0 and 500 (0 = no limit)")
    if "max_per_company" in limits:
        val = limits["max_per_company"]
        if not isinstance(val, int) or not (0 <= val <= 50):
            errors.append("limits.max_per_company must be an integer between 0 and 50 (0 = no limit)")
    if "submission_delay_min_seconds" in limits:
        val = limits["submission_delay_min_seconds"]
        if not isinstance(val, int) or not (0 <= val <= 300):
            errors.append("limits.submission_delay_min_seconds must be an integer between 0 and 300")
    if "submission_delay_max_seconds" in limits:
        val = limits["submission_delay_max_seconds"]
        if not isinstance(val, int) or not (0 <= val <= 600):
            errors.append("limits.submission_delay_max_seconds must be an integer between 0 and 600")
    if "auto_submit_enabled" in limits and not isinstance(limits["auto_submit_enabled"], bool):
        errors.append("limits.auto_submit_enabled must be a boolean")

    sources = body.get("discovery", {}).get("sources", {})
    for key in _SOURCE_KEYS:
        if key in sources and not isinstance(sources[key], bool):
            errors.append(f"discovery.sources.{key} must be a boolean")

    overrides = body.get("discovery", {}).get("source_overrides", {})
    for key in _SOURCE_KEYS:
        if key not in overrides:
            continue
        ov = overrides[key]
        if "auto_submit" in ov:
            val = ov["auto_submit"]
            if val is not None and not isinstance(val, bool):
                errors.append(f"discovery.source_overrides.{key}.auto_submit must be null or boolean")
        if "min_score" in ov:
            val = ov["min_score"]
            if val is not None and (
                not isinstance(val, (int, float)) or not (0.0 <= val <= 1.0)
            ):
                errors.append(f"discovery.source_overrides.{key}.min_score must be null or a float in [0.0, 1.0]")

    email = body.get("email", {})
    alert_adapters = email.get("alert_adapters", {})
    for key in _ALERT_ADAPTER_KEYS:
        if key in alert_adapters and not isinstance(alert_adapters[key], bool):
            errors.append(f"email.alert_adapters.{key} must be a boolean")
    if "classifier" in email:
        threshold = email["classifier"].get("confidence_threshold")
        if threshold is not None:
            if not isinstance(threshold, (int, float)) or not (0.0 <= threshold <= 1.0):
                errors.append("email.classifier.confidence_threshold must be between 0.0 and 1.0")
        llm_fallback = email["classifier"].get("llm_fallback")
        if llm_fallback is not None and not isinstance(llm_fallback, bool):
            errors.append("email.classifier.llm_fallback must be a boolean")

    gh = body.get("github_monitor", {})
    if "enabled" in gh and not isinstance(gh["enabled"], bool):
        errors.append("github_monitor.enabled must be a boolean")
    if "seed_enabled" in gh and not isinstance(gh["seed_enabled"], bool):
        errors.append("github_monitor.seed_enabled must be a boolean")

    gl = body.get("gitlab_monitor", {})
    if "enabled" in gl and not isinstance(gl["enabled"], bool):
        errors.append("gitlab_monitor.enabled must be a boolean")

    oa = body.get("outreach", {})
    if "enabled" in oa and not isinstance(oa["enabled"], bool):
        errors.append("outreach.enabled must be a boolean")
    if "collaboration_enabled" in oa and not isinstance(oa["collaboration_enabled"], bool):
        errors.append("outreach.collaboration_enabled must be a boolean")

    llm = body.get("llm", {})
    if "business_hours_suppress" in llm and not isinstance(llm["business_hours_suppress"], bool):
        errors.append("llm.business_hours_suppress must be a boolean")
    if "business_hours_weekdays_only" in llm and not isinstance(llm["business_hours_weekdays_only"], bool):
        errors.append("llm.business_hours_weekdays_only must be a boolean")
    for field in ("business_hours_start", "business_hours_end"):
        if field in llm:
            val = llm[field]
            if not isinstance(val, int) or not (0 <= val <= 23):
                errors.append(f"llm.{field} must be an integer between 0 and 23")

    return errors


# ------------------------------------------------------------------
# Background rescore
# ------------------------------------------------------------------

def _touches_scoring(body: dict) -> bool:
    """Return True if the update contains any scoring-relevant changes.

    scoring.* weights and blend directly affect every score.
    """
    return "scoring" in body


def _background_rescore(db_path: Path) -> None:
    """Re-score stale/hash-mismatched jobs. Runs in a background thread when scoring weights change."""
    from envoy.scoring.rescore import rescore_stale
    with DatabaseTracker(db_path) as db:
        config = load_config_from_db(db)
        rescore_stale(config, db, force=True)


def _background_submit_awaiting(db_path: Path) -> None:
    """Submit all awaiting_approval apps. Runs in a background thread when auto_submit_enabled is toggled on."""
    from envoy.orchestrator import Orchestrator
    with DatabaseTracker(db_path) as db:
        config = load_config_from_db(db)
        orch = Orchestrator(config, db)
        orch.sweep_awaiting_approval()


# ------------------------------------------------------------------
# GET /api/settings/source-health
# ------------------------------------------------------------------

@router.get("/source-health")
async def get_source_health(db: DatabaseTracker = Depends(get_db)) -> dict:
    config = load_config_from_db(db)
    min_score = config.limits.min_match_score
    min_sample = 100
    rows = db.get_source_health(min_score, min_sample=min_sample)
    sources = [
        {
            **r,
            "flagged": r["qualifying_count"] == 0,          # zero absolute qualifying = dead weight
            "low_avg": r["avg_score"] is not None and r["avg_score"] < 0.4,
        }
        for r in rows
    ]
    return {"min_match_score": min_score, "min_sample": min_sample, "sources": sources}


# ------------------------------------------------------------------
# GET /api/settings
# ------------------------------------------------------------------

@router.get("")
async def get_settings(db: DatabaseTracker = Depends(get_db)):
    return _read_settings(db)


# ------------------------------------------------------------------
# PUT /api/settings
# ------------------------------------------------------------------

@router.put("")
async def put_settings(
    body: dict[str, Any],
    background_tasks: BackgroundTasks,
    request: Request,
    db: DatabaseTracker = Depends(get_db),
):
    errors = _validate_settings(body)
    if errors:
        raise HTTPException(status_code=422, detail=errors)

    scoring = body.get("scoring", {})
    weights = scoring.get("weights", {})
    for key in (*_WEIGHT_KEYS, *_CONTRACT_WEIGHT_KEYS):
        if key in weights:
            db.set_setting(f"scoring.weights.{key}", float(weights[key]))

    if "company_job_blend" in scoring:
        db.set_setting("scoring.company_job_blend", float(scoring["company_job_blend"]))

    if "source_auto_disable" in scoring:
        db.set_setting("scoring.source_auto_disable", bool(scoring["source_auto_disable"]))

    limits = body.get("limits", {})
    if "min_match_score" in limits:
        db.set_setting("limits.min_match_score", float(limits["min_match_score"]))
    if "max_applications_per_day" in limits:
        db.set_setting("limits.max_applications_per_day", int(limits["max_applications_per_day"]))
    if "max_per_company" in limits:
        db.set_setting("limits.max_per_company", int(limits["max_per_company"]))
    if "submission_delay_min_seconds" in limits:
        db.set_setting("limits.submission_delay_min_seconds", int(limits["submission_delay_min_seconds"]))
    if "submission_delay_max_seconds" in limits:
        db.set_setting("limits.submission_delay_max_seconds", int(limits["submission_delay_max_seconds"]))
    if "auto_submit_enabled" in limits:
        val = bool(limits["auto_submit_enabled"])
        prev = db.get_settings().get("limits.auto_submit_enabled", False)
        db.set_setting("limits.auto_submit_enabled", val)
        request.app.state.config.limits.auto_submit_enabled = val
        if val and not prev:
            background_tasks.add_task(_background_submit_awaiting, _DEFAULT_DB)

    application = body.get("application", {})
    if "referral_source" in application:
        db.set_setting("application.referral_source", application["referral_source"])

    sources = body.get("discovery", {}).get("sources", {})
    for key in _SOURCE_KEYS:
        if key in sources:
            db.set_setting(f"discovery.sources.{key}", bool(sources[key]))

    overrides = body.get("discovery", {}).get("source_overrides", {})
    for key in _SOURCE_KEYS:
        if key not in overrides:
            continue
        ov = overrides[key]
        if "auto_submit" in ov:
            db.set_setting(f"discovery.sources.{key}.auto_submit", ov["auto_submit"])
        if "min_score" in ov:
            db.set_setting(f"discovery.sources.{key}.min_score", ov["min_score"])

    email = body.get("email", {})
    alert_adapters = email.get("alert_adapters", {})
    for key in _ALERT_ADAPTER_KEYS:
        if key in alert_adapters:
            db.set_setting(f"email.alert_adapters.{key}", bool(alert_adapters[key]))
    classifier = email.get("classifier", {})
    if "confidence_threshold" in classifier:
        db.set_setting("email.classifier.confidence_threshold", float(classifier["confidence_threshold"]))
    if "llm_fallback" in classifier:
        db.set_setting("email.classifier.llm_fallback", bool(classifier["llm_fallback"]))

    gh = body.get("github_monitor", {})
    if "enabled" in gh:
        db.set_setting("github_monitor.enabled", bool(gh["enabled"]))
    if "seed_enabled" in gh:
        db.set_setting("github_monitor.seed_enabled", bool(gh["seed_enabled"]))

    gl = body.get("gitlab_monitor", {})
    if "enabled" in gl:
        db.set_setting("gitlab_monitor.enabled", bool(gl["enabled"]))

    oa = body.get("outreach", {})
    if "enabled" in oa:
        db.set_setting("outreach.enabled", bool(oa["enabled"]))
    if "collaboration_enabled" in oa:
        db.set_setting("outreach.collaboration_enabled", bool(oa["collaboration_enabled"]))

    llm = body.get("llm", {})
    if "business_hours_suppress" in llm:
        db.set_setting("llm.business_hours_suppress", bool(llm["business_hours_suppress"]))
    if "business_hours_start" in llm:
        db.set_setting("llm.business_hours_start", int(llm["business_hours_start"]))
    if "business_hours_end" in llm:
        db.set_setting("llm.business_hours_end", int(llm["business_hours_end"]))
    if "business_hours_weekdays_only" in llm:
        db.set_setting("llm.business_hours_weekdays_only", bool(llm["business_hours_weekdays_only"]))

    # Keep app-level config in sync so future in-process scoring uses new weights
    request.app.state.config = load_config_from_db(db)

    if _touches_scoring(body):
        background_tasks.add_task(_background_rescore, _DEFAULT_DB)

    return _read_settings(db)


# ------------------------------------------------------------------
# Data management helpers
# ------------------------------------------------------------------

def _delete_rows(conn: sqlite3.Connection, *tables: str) -> dict[str, int]:
    deleted: dict[str, int] = {}
    for table in tables:
        try:
            cur = conn.execute(f"DELETE FROM {table}")  # noqa: S608
            deleted[table] = cur.rowcount
        except Exception:
            deleted[table] = 0
    return deleted


def _delete_candidate(conn: sqlite3.Connection) -> dict[str, int]:
    """Profile, portfolio, blocked questions, learned answers."""
    result = _delete_rows(
        conn,
        "blocked_questions",
        "learned_answers",
        "portfolio_items",
        "candidate_profile",
    )
    conn.commit()
    return result


def _delete_applications(conn: sqlite3.Connection) -> dict[str, int]:
    """Application-level data only — discovered jobs and companies are preserved."""
    result = _delete_rows(
        conn,
        "run_events",          # FK → orchestrator_runs, delete before parent
        "email_log",           # FK → applications
        "outreach_log",        # FK → review_queue
        "review_queue",
        "interview_rounds",    # FK → applications
        "blocked_questions",   # FK → applications + jobs
        "applications",        # → status_history cascades
        "orchestrator_runs",
    )
    conn.commit()
    return result


def _delete_jobs(conn: sqlite3.Connection) -> dict[str, int]:
    """Job and company discovery data. Clears applications first (FK dependency)."""
    # Applications must go before jobs due to FK constraint.
    result = _delete_applications(conn)
    result.update(_delete_rows(
        conn,
        "jobs",                          # → llm_score_cache cascades
        "company_enrichment_history",    # FK → companies
        "companies",
        "wellfound_role_slugs",
        "target_companies",
    ))
    conn.commit()
    return result


def _delete_system(conn: sqlite3.Connection, db: DatabaseTracker) -> dict[str, Any]:
    """Clear caches; reseed settings from config.yaml."""
    result: dict[str, Any] = _delete_rows(
        conn,
        "settings",
        "llm_score_cache",
        "location_compat_cache",
        "exchange_rates",
        "salary_floor_conversions",
        "platform_bid_budgets",
        "github_events_cursor",
        "gitlab_events_cursor",
    )
    conn.commit()
    try:
        from envoy.config import load_config
        db.seed_settings_from_config(load_config())
        result["settings_reseeded"] = True
    except Exception:
        result["settings_reseeded"] = False
    # Reseed bid budgets with free-tier defaults
    try:
        from envoy.database.migration import apply_bid_budget_migration, _DEFAULT_DB as _MIG_DB
        from pathlib import Path as _Path
        _db_path = _Path(str(db.path))
        apply_bid_budget_migration(_db_path)
        result["bid_budgets_reseeded"] = True
    except Exception:
        result["bid_budgets_reseeded"] = False
    return result


# ------------------------------------------------------------------
# DELETE /api/settings/data/{category}
# ------------------------------------------------------------------

@router.delete("/data/{category}")
async def delete_data(
    category: str,
    body: dict[str, Any] = Body(default={}),
    db: DatabaseTracker = Depends(get_db),
):
    if category not in ("candidate", "applications", "jobs", "system", "all"):
        raise HTTPException(status_code=404, detail="Unknown category")

    if category == "all" and body.get("confirm") != "RESET":
        raise HTTPException(
            status_code=422,
            detail='Body must contain {"confirm": "RESET"}',
        )

    conn = db._conn
    deleted: dict[str, Any] = {}

    if category in ("candidate", "all"):
        deleted.update(_delete_candidate(conn))
    if category == "applications":
        deleted.update(_delete_applications(conn))
    if category in ("jobs", "all"):
        deleted.update(_delete_jobs(conn))
    if category in ("system", "all"):
        deleted.update(_delete_system(conn, db))

    return {"category": category, "deleted": deleted}


# ------------------------------------------------------------------
# GET  /api/settings/bid-budgets
# PUT  /api/settings/bid-budgets/{platform}
# ------------------------------------------------------------------

from envoy.database.migration import _PLATFORM_BID_DEFAULTS as _BID_DEFAULTS

_BID_LIMITED_PLATFORMS = set(_BID_DEFAULTS.keys())


@router.get("/bid-budgets")
async def get_bid_budgets(db: DatabaseTracker = Depends(get_db)):
    """Return current bid budget state for all bid-limited freelance platforms.

    Includes period auto-reset: if a platform's period has expired it is
    refilled before the value is returned.
    """
    budgets = []
    for platform in sorted(_BID_LIMITED_PLATFORMS):
        try:
            row = db.get_bid_budget(platform)
            if row is not None:
                budgets.append(row)
        except Exception:
            pass  # table may not exist on old DBs — return empty list gracefully
    return {"budgets": budgets}


@router.put("/bid-budgets/{platform}")
async def update_bid_budget(
    platform: str,
    body: dict[str, Any],
    db: DatabaseTracker = Depends(get_db),
):
    """Update a platform's bid budget.

    Accepted body fields (all optional):
      proposals_remaining  — override remaining count for the current period
      proposals_per_period — change the default allocation for future periods
      period_days          — change the period length (default 30)
      reset_period         — if true, restart the period from today

    Returns the updated budget row.
    """
    if platform not in _BID_LIMITED_PLATFORMS:
        raise HTTPException(
            status_code=404,
            detail=f"Platform {platform!r} is not bid-limited. "
                   f"Valid platforms: {sorted(_BID_LIMITED_PLATFORMS)}",
        )

    remaining = body.get("proposals_remaining")
    per_period = body.get("proposals_per_period")
    period_days = body.get("period_days")
    reset_period = bool(body.get("reset_period", False))

    if remaining is not None and (not isinstance(remaining, int) or remaining < 0):
        raise HTTPException(status_code=422, detail="proposals_remaining must be a non-negative integer")
    if per_period is not None and (not isinstance(per_period, int) or per_period < 1):
        raise HTTPException(status_code=422, detail="proposals_per_period must be a positive integer")
    if period_days is not None and (not isinstance(period_days, int) or period_days < 1):
        raise HTTPException(status_code=422, detail="period_days must be a positive integer")

    db.set_bid_budget(
        platform,
        proposals_remaining=remaining,
        proposals_per_period=per_period,
        period_days=period_days,
        reset_period=reset_period,
    )
    return db.get_bid_budget(platform)


# ------------------------------------------------------------------
# GET /api/settings/backup
# ------------------------------------------------------------------

@router.get("/backup")
async def download_backup():
    """Stream a hot backup of the SQLite database."""
    src = sqlite3.connect(str(_DEFAULT_DB))
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    dst = sqlite3.connect(tmp.name)
    src.backup(dst)
    src.close()
    dst.close()
    filename = f"envoy_backup_{datetime.now().strftime('%Y-%m-%dT%H-%M')}.db"
    return FileResponse(
        tmp.name,
        media_type="application/octet-stream",
        filename=filename,
        background=BackgroundTask(os.unlink, tmp.name),
    )
