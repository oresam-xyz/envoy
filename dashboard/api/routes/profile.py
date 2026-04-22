"""
GET    /api/profile
PUT    /api/profile
GET    /api/profile/resume/structure
POST   /api/profile/resume/extract
POST   /api/profile/cv/preview
GET    /api/portfolio
POST   /api/portfolio
PUT    /api/portfolio/reorder
PUT    /api/portfolio/{id}
DELETE /api/portfolio/{id}
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import ValidationError

from envoy.candidate.profile import (
    CandidateProfile,
    extract_resume_text,
    load_profile,
    save_profile,
)
from envoy.database.tracker import DatabaseTracker, _DEFAULT_DB
from envoy.integrations.gitlab import GitLabClient, extract_gitlab_namespace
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
async def get_profile(db: DatabaseTracker = Depends(get_db)):
    profile = load_profile(db)
    if profile is None:
        return {"exists": False}
    return profile.model_dump()


# ------------------------------------------------------------------
# GET /api/profile/photo
# ------------------------------------------------------------------

@router.get("/photo")
async def get_profile_photo(db: DatabaseTracker = Depends(get_db)):
    profile = load_profile(db)
    if profile is None or not profile.photo_path:
        raise HTTPException(status_code=404, detail="No profile photo set")
    path = Path(profile.photo_path)
    if not path.exists():
        raise HTTPException(status_code=404, detail="Photo file not found")
    return FileResponse(path)


# ------------------------------------------------------------------
# POST /api/profile/photo  (upload)
# ------------------------------------------------------------------

_PHOTO_DIR = Path.home() / ".envoy"
_ALLOWED_PHOTO_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


@router.post("/photo")
async def upload_profile_photo(file: UploadFile, db: DatabaseTracker = Depends(get_db)):
    suffix = Path(file.filename or "").suffix.lower()
    if suffix not in _ALLOWED_PHOTO_SUFFIXES:
        raise HTTPException(status_code=400, detail="Unsupported image format")
    dest = _PHOTO_DIR / f"profile_photo{suffix}"
    _PHOTO_DIR.mkdir(parents=True, exist_ok=True)
    data = await file.read()
    dest.write_bytes(data)
    # update photo_path in profile
    profile = load_profile(db)
    existing = profile.model_dump() if profile else {}
    existing["photo_path"] = str(dest)
    save_profile(db, existing)
    return {"photo_path": str(dest)}


# ------------------------------------------------------------------
# PUT /api/profile
# ------------------------------------------------------------------

def _import_gitlab_namespace_if_needed(
    body: dict,
    db: DatabaseTracker,
    existing: "CandidateProfile | None" = None,
) -> tuple[int, list[str], list[int]]:
    """
    If portfolio_url or github_url in the saved profile body is a GitLab namespace URL,
    fetch all public projects and insert any not already tracked by URL.
    Skipped entirely when the URL hasn't changed from the previously saved profile.
    Returns (count_imported, unique_languages, imported_item_ids).
    """
    namespace = None
    for field in ("portfolio_url", "github_url"):
        namespace = extract_gitlab_namespace(body.get(field) or "")
        if namespace:
            # Skip if this exact URL was already saved — nothing new to import
            if existing and extract_gitlab_namespace(getattr(existing, field, None) or "") == namespace:
                return 0, [], []
            break
    if not namespace:
        return 0, [], []

    existing_urls = {
        dict(r).get("url") for r in db.get_portfolio_items()
    }

    try:
        with GitLabClient() as client:
            projects, languages = client.fetch_namespace_projects(namespace)
    except Exception:
        return 0, [], []

    count = 0
    imported_ids: list[int] = []
    for project in projects:
        if project.get("url") in existing_urls:
            continue
        item_id = db.upsert_portfolio_item(project)
        imported_ids.append(item_id)
        count += 1
    return count, languages, imported_ids


def _salary_fields_changed(old: CandidateProfile | None, new: CandidateProfile) -> bool:
    if old is None:
        return bool(new.salary_floor)
    return old.salary_floor != new.salary_floor or old.salary_currency != new.salary_currency


def _background_generate_skills_and_search_terms(db_path: Path, role_description: str) -> None:
    """Background task: extract skills + generate search terms from role description via LLM."""
    from envoy.llm.client import build_llm_client
    from envoy.candidate.role_description import review_role_description
    from envoy.candidate.search_terms import generate_search_terms

    with DatabaseTracker(db_path) as db:
        profile = load_profile(db)
        if not profile:
            return

        structured = db.load_resume_structured()
        portfolio = [_parse_portfolio_row(r) for r in db.get_portfolio_items()]

        with build_llm_client() as llm:
            try:
                review = review_role_description(role_description, llm)
                extracted_skills: list[str] = review.get("extracted", {}).get("skills") or []
            except Exception:
                logger.exception("Background skill extraction failed")
                extracted_skills = []

            try:
                search_terms = generate_search_terms(
                    role_description=role_description,
                    resume_structured=structured,
                    portfolio_items=portfolio,
                    profile=profile,
                    llm=llm,
                )
            except Exception:
                logger.exception("Background search term generation failed")
                search_terms = []

        updates: dict = {}
        if extracted_skills:
            existing = set(profile.skills or [])
            new_skills = [s for s in extracted_skills if s not in existing]
            if new_skills:
                updates["skills"] = list(profile.skills or []) + new_skills
                logger.info("Background profile generation added %d skills", len(new_skills))

        if search_terms:
            updates["roles"] = search_terms
            logger.info("Background profile generation set %d search terms", len(search_terms))

        if updates:
            updated = profile.model_copy(update=updates)
            save_profile(db, updated)


def _background_enrich_portfolios(db_path: Path, item_ids: list[int]) -> None:
    """Background task: extract tech stacks and generate CV summaries from portfolio READMEs via LLM."""
    from envoy.llm.client import build_llm_client
    from envoy.portfolio.enrichment import extract_tech_stack_batch, generate_description_batch

    with DatabaseTracker(db_path) as db:
        all_items = db.get_portfolio_items()
        id_set = set(item_ids)
        target_items = [
            _parse_portfolio_row(r) for r in all_items if r["id"] in id_set
        ]
        # Only enrich items that have readme content to generate from.
        target_items = [it for it in target_items if it.get("readme")]

        if not target_items:
            return

        all_new_skills: list[str] = []

        with build_llm_client() as llm:
            # Generate CV descriptions for items that don't have one yet.
            descriptions = generate_description_batch(target_items, llm)
            for item_id, description in descriptions.items():
                db.upsert_portfolio_item({"id": item_id, "description": description})

            batch_size = 4
            for i in range(0, len(target_items), batch_size):
                batch = target_items[i : i + batch_size]
                results = extract_tech_stack_batch(batch, llm)

                for item_id, techs in results.items():
                    if not techs:
                        continue
                    item = next((it for it in target_items if it["id"] == item_id), None)
                    if not item:
                        continue
                    existing_tech = item.get("tech_stack") or []
                    merged_tech = existing_tech + [t for t in techs if t not in existing_tech]
                    db.upsert_portfolio_item({"id": item_id, "tech_stack": merged_tech})
                    all_new_skills.extend(techs)

        if all_new_skills:
            profile = load_profile(db)
            if profile:
                existing_skills = set(profile.skills or [])
                new_skills = [s for s in dict.fromkeys(all_new_skills) if s not in existing_skills]
                if new_skills:
                    updated_skills = list(profile.skills or []) + new_skills
                    updated = profile.model_copy(update={"skills": updated_skills})
                    save_profile(db, updated)
                    logger.info("Background enrichment added %d skills: %s", len(new_skills), new_skills)


@router.put("")
async def put_profile(
    body: dict[str, Any],
    background_tasks: BackgroundTasks,
    db: DatabaseTracker = Depends(get_db),
):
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
        from envoy.candidate.salary import compute_and_store_floor_conversions
        compute_and_store_floor_conversions(profile, db)

    imported, languages, imported_ids = _import_gitlab_namespace_if_needed(body, db, existing)
    result = profile.model_dump()

    if languages:
        existing_skills = set(profile.skills or [])
        new_skills = [lang for lang in languages if lang not in existing_skills]
        if new_skills:
            updated_skills = list(profile.skills or []) + new_skills
            updated = profile.model_copy(update={"skills": updated_skills})
            save_profile(db, updated)
            result["skills"] = updated_skills
            result["_gitlab_skills_added"] = new_skills

    if imported:
        result["_gitlab_imported"] = imported

    if imported_ids:
        background_tasks.add_task(_background_enrich_portfolios, _DEFAULT_DB, imported_ids)

    role_desc = (body.get("role_description") or "").strip()
    if role_desc:
        background_tasks.add_task(_background_generate_skills_and_search_terms, _DEFAULT_DB, role_desc)

    return result


# ------------------------------------------------------------------
# POST /api/profile/role-description/review
# ------------------------------------------------------------------

@router.post("/role-description/review")
async def review_role_description_endpoint(body: dict[str, Any], db: DatabaseTracker = Depends(get_db)):
    """Extract structured preferences from a free-text role description.

    Body: {"description": "..."}

    Returns: {extracted: {...}, missing: [...], ambiguous: [...]}
    """
    import asyncio

    description = (body.get("description") or "").strip()
    if not description:
        raise HTTPException(status_code=422, detail="description is required")

    def _run():
        from envoy.llm.client import build_llm_client
        from envoy.candidate.role_description import review_role_description
        with build_llm_client() as llm:
            return review_role_description(description, llm)

    try:
        return await asyncio.get_event_loop().run_in_executor(None, _run)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=f"LLM parse failed: {exc}")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Review failed: {exc}")


# ------------------------------------------------------------------
# POST /api/profile/search-terms/generate
# ------------------------------------------------------------------

@router.post("/search-terms/generate")
async def generate_search_terms_endpoint(body: dict[str, Any], db: DatabaseTracker = Depends(get_db)):
    """Generate job board search terms from role description + resume + portfolio.

    Body: {"description": "..."}

    Returns: {"search_terms": ["term1", "term2", ...]}
    """
    import asyncio

    description = (body.get("description") or "").strip()
    if not description:
        raise HTTPException(status_code=422, detail="description is required")

    # Read all DB state on main thread before dispatching to executor
    profile = load_profile(db)
    structured = db.load_resume_structured()
    portfolio = [_parse_portfolio_row(r) for r in db.get_portfolio_items()]

    def _run():
        from envoy.llm.client import build_llm_client
        from envoy.candidate.search_terms import generate_search_terms

        with build_llm_client() as llm:
            return generate_search_terms(
                role_description=description,
                resume_structured=structured,
                portfolio_items=portfolio,
                profile=profile,
                llm=llm,
            )

    try:
        terms = await asyncio.get_event_loop().run_in_executor(None, _run)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=f"LLM parse failed: {exc}")
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Generation failed: {exc}")

    return {"search_terms": terms}


# ------------------------------------------------------------------
# GET /api/profile/resume/structure
# ------------------------------------------------------------------

@router.get("/resume/structure")
async def get_resume_structure(db: DatabaseTracker = Depends(get_db)):
    """Return the stored structured resume JSON, or 404 if not yet extracted."""
    data = db.load_resume_structured()
    if data is None:
        raise HTTPException(status_code=404, detail="No structured resume found. Run extraction first.")
    return data


# ------------------------------------------------------------------
# POST /api/profile/resume/upload
# ------------------------------------------------------------------

@router.post("/resume/upload")
async def upload_resume(file: UploadFile):
    """Save an uploaded PDF to ~/.envoy/resumes/ and return the absolute path.

    Returns: {"path": "/absolute/path/to/file.pdf"}
    """
    import shutil

    if not file.filename or not file.filename.lower().endswith(".pdf"):
        raise HTTPException(status_code=422, detail="Only PDF files are accepted")

    dest_dir = Path.home() / ".envoy" / "resumes"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / file.filename

    with dest.open("wb") as f:
        shutil.copyfileobj(file.file, f)

    return {"path": str(dest.resolve())}


# ------------------------------------------------------------------
# POST /api/profile/resume/extract
# ------------------------------------------------------------------

@router.post("/resume/extract")
async def extract_resume_structure(db: DatabaseTracker = Depends(get_db)):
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
    import asyncio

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

    existing_raw = db.load_candidate_profile() or {}

    def _run_llm():
        from envoy.llm.client import build_llm_client
        from envoy.resume.extractor import extract_structure
        with build_llm_client() as llm:
            return extract_structure(resume_text, llm)

    try:
        structured = await asyncio.get_event_loop().run_in_executor(None, _run_llm)
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=f"LLM parse failed: {exc}")

    # DB writes back on main thread
    db.save_resume_structured(structured)

    from envoy.resume.extractor import extract_photo_from_pdf, map_to_profile_fields

    photo_path: str | None = None
    if profile.resume_path and not existing_raw.get("photo_path"):
        photo_path = extract_photo_from_pdf(profile.resume_path)

    profile_updates = map_to_profile_fields(
        structured,
        existing_profile=existing_raw,
        resume_path=profile.resume_path,
    )
    if photo_path:
        profile_updates.setdefault("photo_path", photo_path)

    if profile_updates:
        merged = {**existing_raw, **profile_updates}
        try:
            merged_profile = CandidateProfile.model_validate(merged)
            save_profile(db, merged_profile)
        except ValidationError:
            logger.warning("map_to_profile_fields produced invalid fields; skipping merge")
            profile_updates = {}

    return {"ok": True, "preview": structured, "profile_fields_updated": sorted(profile_updates.keys())}


# ------------------------------------------------------------------
# POST /api/profile/cv/preview
# ------------------------------------------------------------------

@router.post("/cv/preview")
async def preview_cv(body: dict[str, Any], db: DatabaseTracker = Depends(get_db)):
    """Tailor the CV against an ad-hoc JD and return the PDF.

    Body: {"title": "...", "description": "..."}

    Responses:
        200: PDF bytes (application/pdf)
        404: profile or structured resume not found
        422: missing title or description
        500: tailoring or render failed
    """
    import asyncio
    from fastapi.responses import Response as FastAPIResponse

    title = (body.get("title") or "").strip()
    description = (body.get("description") or "").strip()
    if not title or not description:
        raise HTTPException(status_code=422, detail="title and description are required")

    profile = load_profile(db)
    if profile is None:
        raise HTTPException(status_code=404, detail="No candidate profile found")

    structured = db.load_resume_structured()
    if structured is None:
        raise HTTPException(status_code=404, detail="No structured resume found. Run extraction first.")

    # Read all DB state on main thread
    items = [dict(r) for r in db.get_portfolio_items()]
    job = {"title": title, "description": description}
    photo_path = profile.photo_path
    email = profile.email

    # Merge profile fields not present in the extracted structured resume
    extras: dict = {}
    if profile.skills and "skills" not in structured:
        extras["skills"] = profile.skills
    if profile.linkedin_url and "linkedin_url" not in structured:
        extras["linkedin_url"] = profile.linkedin_url
    structured_for_render = {**structured, **extras} if extras else structured

    def _run_llm():
        from envoy.llm.client import build_llm_client
        from envoy.resume.tailor import select_projects, tailor
        from envoy.resume.renderer import render_pdf

        with build_llm_client() as llm:
            selected_projects = select_projects(items, job, llm)
            tailored_cv = tailor(structured_for_render, job, None, selected_projects, llm)

        if email:
            user, _, domain = email.partition("@")
            tailored_cv["email"] = f"{user}+preview@{domain}"

        return render_pdf(tailored_cv, photo_path=photo_path)

    try:
        pdf_bytes = await asyncio.get_event_loop().run_in_executor(None, _run_llm)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Preview failed: {exc}") from exc

    return FastAPIResponse(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": 'inline; filename="cv_preview.pdf"'},
    )


# ------------------------------------------------------------------
# GET /api/portfolio
# ------------------------------------------------------------------

@portfolio_router.get("")
async def get_portfolio(db: DatabaseTracker = Depends(get_db)):
    rows = db.get_portfolio_items()
    return {"items": [_parse_portfolio_row(r) for r in rows]}


# ------------------------------------------------------------------
# POST /api/portfolio
# ------------------------------------------------------------------

@portfolio_router.post("")
async def create_portfolio_item(body: dict[str, Any], db: DatabaseTracker = Depends(get_db)):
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
async def reorder_portfolio(body: dict[str, Any], db: DatabaseTracker = Depends(get_db)):
    ids = body.get("ids")
    if not isinstance(ids, list):
        raise HTTPException(status_code=422, detail="ids must be a list")
    db.reorder_portfolio_items([int(i) for i in ids])
    return {"ok": True}


# ------------------------------------------------------------------
# PUT /api/portfolio/{item_id}
# ------------------------------------------------------------------

@portfolio_router.put("/{item_id}")
async def update_portfolio_item(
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
async def delete_portfolio_item(item_id: int, db: DatabaseTracker = Depends(get_db)):
    db.delete_portfolio_item(item_id)
    return {"deleted": True}


# ------------------------------------------------------------------
# POST /api/portfolio/enrich-summaries
# Trigger LLM summary generation for all items that lack a summary.
# ------------------------------------------------------------------

@portfolio_router.post("/enrich-summaries")
async def enrich_portfolio_summaries(
    background_tasks: BackgroundTasks,
    db: DatabaseTracker = Depends(get_db),
):
    rows = db.get_portfolio_items()
    needs_description = [
        r["id"] for r in rows
        if r.get("readme") and not (r.get("description") or "").strip()
    ]
    if not needs_description:
        return {"queued": 0}
    background_tasks.add_task(_background_enrich_portfolios, _DEFAULT_DB, needs_description)
    return {"queued": len(needs_description)}
