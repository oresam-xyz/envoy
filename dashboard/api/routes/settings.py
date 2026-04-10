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
_WEIGHT_KEYS = ("stability", "culture", "compensation", "funding", "salary", "recency", "remote")
_CONTRACT_WEIGHT_KEYS = ("rate_vs_market", "contract_length_score", "extension_likelihood", "ir35_penalty", "client_type")
_SOURCE_KEYS = (
    "remotive", "hn_who_is_hiring", "greenhouse", "lever",
    "smartrecruiters", "careerjunction", "pnet", "executive_placements", "emerge", "hire_resolve",
    "jobspresso",
    "wellfound", "peopleperhour", "freelancer", "twine", "truelancer", "upwork",
    "weworkremotely", "jobicy", "working_nomads",
    "arc_dev",
    "indeed",
    "mozilla",
    "anthropic_jobs",
    "hitmarker",
)  # mock_board excluded — dev-only
_ALERT_ADAPTER_KEYS = ("careerjunction_alert", "executiveplacements_alert", "fiverr_alert", "twine_alert")


def _read_settings(db: DatabaseTracker) -> dict:
    """Build the structured settings object from the flat DB dict."""
    flat = db.get_settings()

    def get(key: str, default=None):
        return flat.get(key, default)

    return {
        "scoring": {
            "company_job_blend": get("scoring.company_job_blend", 0.5),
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
            },
        },
        "limits": {
            "max_applications_per_day":   get("limits.max_applications_per_day", 20),
            "min_match_score":            get("limits.min_match_score", 0.6),
            "max_per_company":            get("limits.max_per_company", 1),
            "submission_delay_min_seconds": get("limits.submission_delay_min_seconds", 45),
            "submission_delay_max_seconds": get("limits.submission_delay_max_seconds", 90),
        },
        "application": {
            "referral_source": get("application.referral_source", ""),
        },
        "discovery": {
            "sources": {k: get(f"discovery.sources.{k}", False) for k in _SOURCE_KEYS},
        },
        "email": {
            "alert_adapters": {k: get(f"email.alert_adapters.{k}", True) for k in _ALERT_ADAPTER_KEYS},
            "classifier": {
                "confidence_threshold": get("email.classifier.confidence_threshold", 0.7),
                "llm_fallback":         get("email.classifier.llm_fallback", True),
            },
        },
        "github_monitor": {
            "enabled": get("github_monitor.enabled", False),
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

    sources = body.get("discovery", {}).get("sources", {})
    for key in _SOURCE_KEYS:
        if key in sources and not isinstance(sources[key], bool):
            errors.append(f"discovery.sources.{key} must be a boolean")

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

    application = body.get("application", {})
    if "referral_source" in application:
        db.set_setting("application.referral_source", application["referral_source"])

    sources = body.get("discovery", {}).get("sources", {})
    for key in _SOURCE_KEYS:
        if key in sources:
            db.set_setting(f"discovery.sources.{key}", bool(sources[key]))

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
    """Profile, portfolio, blocked questions."""
    result = _delete_rows(
        conn,
        "blocked_questions",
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
    )
    conn.commit()
    try:
        from envoy.config import load_config
        db.seed_settings_from_config(load_config())
        result["settings_reseeded"] = True
    except Exception:
        result["settings_reseeded"] = False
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
