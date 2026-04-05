"""
GET /api/settings
PUT /api/settings
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

from job_agent.database.tracker import DatabaseTracker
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
# GET /api/settings
# ------------------------------------------------------------------

@router.get("")
def get_settings(db: DatabaseTracker = Depends(get_db)):
    return _read_settings(db)


# ------------------------------------------------------------------
# PUT /api/settings
# ------------------------------------------------------------------

@router.put("")
def put_settings(body: dict[str, Any], db: DatabaseTracker = Depends(get_db)):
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

    return _read_settings(db)
