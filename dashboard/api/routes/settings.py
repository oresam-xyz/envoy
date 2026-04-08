"""
GET /api/settings
PUT /api/settings
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request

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
)  # mock_board excluded — dev-only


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
            "max_applications_per_day": get("limits.max_applications_per_day", 20),
            "min_match_score":          get("limits.min_match_score", 0.6),
        },
        "application": {
            "referral_source": get("application.referral_source", ""),
            "mode": get("application.mode", "manual"),
        },
        "discovery": {
            "sources": {k: get(f"discovery.sources.{k}", False) for k in _SOURCE_KEYS},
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

    sources = body.get("discovery", {}).get("sources", {})
    for key in _SOURCE_KEYS:
        if key in sources and not isinstance(sources[key], bool):
            errors.append(f"discovery.sources.{key} must be a boolean")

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

    application = body.get("application", {})
    if "referral_source" in application:
        db.set_setting("application.referral_source", application["referral_source"])
    if "mode" in application:
        val = application["mode"]
        if val not in ("auto", "manual"):
            raise HTTPException(status_code=422, detail=["application.mode must be 'auto' or 'manual'"])
        db.set_setting("application.mode", val)

    sources = body.get("discovery", {}).get("sources", {})
    for key in _SOURCE_KEYS:
        if key in sources:
            db.set_setting(f"discovery.sources.{key}", bool(sources[key]))

    # Keep app-level config in sync so future in-process scoring uses new weights
    request.app.state.config = load_config_from_db(db)

    if _touches_scoring(body):
        background_tasks.add_task(_background_rescore, _DEFAULT_DB)

    return _read_settings(db)
