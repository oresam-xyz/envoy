"""
GET /api/settings
PUT /api/settings
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request

from job_agent.database.tracker import DatabaseTracker, _DEFAULT_DB
from job_agent.config import load_config_from_db
from ..deps import get_db

router = APIRouter()

# Keys exposed by the dashboard settings UI (subset of all seeded settings)
_WEIGHT_KEYS = ("stability", "culture", "compensation", "funding", "salary", "recency", "remote")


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
            },
        },
        "limits": {
            "max_applications_per_day": get("limits.max_applications_per_day", 20),
            "min_match_score":          get("limits.min_match_score", 0.6),
        },
        "candidate": {
            "remote_ok": get("candidate.remote_ok", True),
            "roles":     get("candidate.roles", []),
            "locations": get("candidate.locations", []),
        },
        "application": {
            "referral_source": get("application.referral_source", ""),
        },
    }


def _validate_settings(body: dict) -> list[str]:
    """Return a list of validation error messages. Empty list = valid."""
    errors: list[str] = []

    scoring = body.get("scoring", {})
    weights = scoring.get("weights", {})
    for key in _WEIGHT_KEYS:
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

    return errors


# ------------------------------------------------------------------
# Background rescore
# ------------------------------------------------------------------

def _touches_scoring(body: dict) -> bool:
    """Return True if the update contains any scoring-relevant changes.

    scoring.* weights and blend directly affect every score.
    candidate.remote_ok and candidate.locations affect the remote signal
    and location disqualifier. candidate.roles and limit/application keys
    do not change scores so they don't warrant a rescore.
    """
    if "scoring" in body:
        return True
    cand = body.get("candidate", {})
    return bool({"remote_ok", "locations"} & cand.keys())


def _background_rescore(db_path: Path) -> None:
    """Rescore all jobs with a fresh DB connection. Runs in a background thread."""
    from job_agent.scoring.run import rescore_all
    with DatabaseTracker(db_path) as db:
        config = load_config_from_db(db)
        rescore_all(config, db)


# ------------------------------------------------------------------
# GET /api/settings
# ------------------------------------------------------------------

@router.get("")
def get_settings(db: DatabaseTracker = Depends(get_db)):
    return _read_settings(db)


# ------------------------------------------------------------------
# PUT /api/settings
# ------------------------------------------------------------------

@router.put("")
def put_settings(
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
    for key in _WEIGHT_KEYS:
        if key in weights:
            db.set_setting(f"scoring.weights.{key}", float(weights[key]))

    if "company_job_blend" in scoring:
        db.set_setting("scoring.company_job_blend", float(scoring["company_job_blend"]))

    limits = body.get("limits", {})
    if "min_match_score" in limits:
        db.set_setting("limits.min_match_score", float(limits["min_match_score"]))
    if "max_applications_per_day" in limits:
        db.set_setting("limits.max_applications_per_day", int(limits["max_applications_per_day"]))

    candidate = body.get("candidate", {})
    for key in ("remote_ok", "roles", "locations"):
        if key in candidate:
            db.set_setting(f"candidate.{key}", candidate[key])

    application = body.get("application", {})
    if "referral_source" in application:
        db.set_setting("application.referral_source", application["referral_source"])

    # Keep app-level config in sync so future in-process scoring uses new weights
    request.app.state.config = load_config_from_db(db)

    if _touches_scoring(body):
        background_tasks.add_task(_background_rescore, _DEFAULT_DB)

    return _read_settings(db)
