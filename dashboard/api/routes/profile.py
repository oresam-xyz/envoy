"""
GET    /api/profile
PUT    /api/profile
GET    /api/portfolio
POST   /api/portfolio
PUT    /api/portfolio/reorder
PUT    /api/portfolio/{id}
DELETE /api/portfolio/{id}
"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import ValidationError

from job_agent.candidate.profile import (
    CandidateProfile,
    extract_resume_text,
    load_profile,
    save_profile,
)
from job_agent.database.tracker import DatabaseTracker
from job_agent.integrations.gitlab import GitLabClient, extract_gitlab_namespace
from ..deps import get_db

router = APIRouter()
portfolio_router = APIRouter()


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------

def _parse_portfolio_row(row) -> dict:
    """Convert a portfolio_items sqlite3.Row to a dict with JSON columns parsed."""
    d = dict(row)
    for field in ("tech_stack",):
        if d.get(field):
            try:
                d[field] = json.loads(d[field])
            except (json.JSONDecodeError, TypeError):
                d[field] = []
        else:
            d[field] = []
    return d


# ------------------------------------------------------------------
# GET /api/profile
# ------------------------------------------------------------------

@router.get("")
def get_profile(db: DatabaseTracker = Depends(get_db)):
    profile = load_profile(db)
    if profile is None:
        return {"exists": False}
    return profile.model_dump()


# ------------------------------------------------------------------
# PUT /api/profile
# ------------------------------------------------------------------

def _import_gitlab_namespace_if_needed(body: dict, db: DatabaseTracker) -> int:
    """
    If portfolio_url or github_url in the saved profile body is a GitLab namespace URL,
    fetch all public projects and insert any not already tracked by URL.
    Returns the count of newly inserted items.
    """
    namespace = None
    for field in ("portfolio_url", "github_url"):
        namespace = extract_gitlab_namespace(body.get(field) or "")
        if namespace:
            break
    if not namespace:
        return 0

    existing_urls = {
        dict(r).get("url") for r in db.get_portfolio_items()
    }

    try:
        with GitLabClient() as client:
            projects = client.fetch_namespace_projects(namespace)
    except Exception:
        return 0

    count = 0
    for project in projects:
        if project.get("url") in existing_urls:
            continue
        db.upsert_portfolio_item(project)
        count += 1
    return count


def _salary_fields_changed(old: CandidateProfile | None, new: CandidateProfile) -> bool:
    if old is None:
        return bool(new.salary_floor)
    return old.salary_floor != new.salary_floor or old.salary_currency != new.salary_currency


@router.put("")
def put_profile(body: dict[str, Any], db: DatabaseTracker = Depends(get_db)):
    existing = load_profile(db)
    try:
        profile = CandidateProfile.model_validate(body)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=exc.errors())
    save_profile(db, profile)

    if _salary_fields_changed(existing, profile):
        # If the currency itself changed, stale conversions for the old currency are invalid
        if existing and existing.salary_currency != profile.salary_currency:
            db.clear_salary_floor_conversions()
        from job_agent.candidate.salary import compute_and_store_floor_conversions
        compute_and_store_floor_conversions(profile, db)

    imported = _import_gitlab_namespace_if_needed(body, db)
    result = profile.model_dump()
    if imported:
        result["_gitlab_imported"] = imported
    return result


# ------------------------------------------------------------------
# POST /api/profile/resume/extract
# ------------------------------------------------------------------

@router.post("/resume/extract")
def extract_resume_structure(db: DatabaseTracker = Depends(get_db)):
    """Extract structured JSON from the candidate's resume PDF via LLM.

    Reads resume_text (PDF extraction), calls extract_structure(), saves the
    result to resume_structured_json, and returns a preview.

    Idempotent — re-running overwrites the stored structure.

    Responses:
        200: {"ok": true, "preview": {…structured dict…}}
        404: profile not found
        422: no resume_path set, or could not extract text from PDF
        500: LLM parse failed
    """
    profile = load_profile(db)
    if profile is None:
        raise HTTPException(status_code=404, detail="No candidate profile found")

    if not profile.resume_path:
        raise HTTPException(status_code=422, detail="No resume_path set on profile")

    resume_text = extract_resume_text(profile.resume_path)
    if not resume_text:
        raise HTTPException(
            status_code=422,
            detail=f"Could not extract text from resume at {profile.resume_path!r}",
        )

    try:
        from job_agent.llm.client import LLMClient
        from job_agent.resume.extractor import extract_structure
        with LLMClient() as llm:
            structured = extract_structure(resume_text, llm)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=f"LLM parse failed: {exc}")

    db.save_resume_structured(structured)
    return {"ok": True, "preview": structured}


# ------------------------------------------------------------------
# GET /api/portfolio
# ------------------------------------------------------------------

@portfolio_router.get("")
def get_portfolio(db: DatabaseTracker = Depends(get_db)):
    rows = db.get_portfolio_items()
    return {"items": [_parse_portfolio_row(r) for r in rows]}


# ------------------------------------------------------------------
# POST /api/portfolio
# ------------------------------------------------------------------

@portfolio_router.post("")
def create_portfolio_item(body: dict[str, Any], db: DatabaseTracker = Depends(get_db)):
    if not body.get("title"):
        raise HTTPException(status_code=422, detail="title is required")
    body.pop("id", None)
    item_id = db.upsert_portfolio_item(body)
    rows = db.get_portfolio_items()
    for r in rows:
        if r["id"] == item_id:
            return _parse_portfolio_row(r)
    return {"id": item_id}


# ------------------------------------------------------------------
# PUT /api/portfolio/reorder  (must be before /{item_id})
# ------------------------------------------------------------------

@portfolio_router.put("/reorder")
def reorder_portfolio(body: dict[str, Any], db: DatabaseTracker = Depends(get_db)):
    ids = body.get("ids")
    if not isinstance(ids, list):
        raise HTTPException(status_code=422, detail="ids must be a list")
    db.reorder_portfolio_items([int(i) for i in ids])
    return {"ok": True}


# ------------------------------------------------------------------
# PUT /api/portfolio/{item_id}
# ------------------------------------------------------------------

@portfolio_router.put("/{item_id}")
def update_portfolio_item(
    item_id: int, body: dict[str, Any], db: DatabaseTracker = Depends(get_db)
):
    body["id"] = item_id
    db.upsert_portfolio_item(body)
    rows = db.get_portfolio_items()
    for r in rows:
        if r["id"] == item_id:
            return _parse_portfolio_row(r)
    raise HTTPException(status_code=404, detail="Portfolio item not found")


# ------------------------------------------------------------------
# DELETE /api/portfolio/{item_id}
# ------------------------------------------------------------------

@portfolio_router.delete("/{item_id}")
def delete_portfolio_item(item_id: int, db: DatabaseTracker = Depends(get_db)):
    db.delete_portfolio_item(item_id)
    return {"deleted": True}
