"""GET /api/jobs  and  GET /api/jobs/{id}"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel

from envoy.database.tracker import DatabaseTracker
from ..deps import get_db

router = APIRouter()


def _parse_risk_signals(raw) -> list | None:
    if raw is None:
        return None
    if isinstance(raw, list):
        return raw
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, list) else None
    except (json.JSONDecodeError, TypeError):
        return None


_STAGE_STATES: dict[str, tuple[str, ...]] = {
    "discovered": ("pending", "form_fetched", "ready_to_submit"),
    "applied":    ("submitted", "rejected", "ats_blocked", "submit_failed"),
    "active":     ("interview_scheduled", "assessment_sent", "offer_received"),
}


def _row_to_job_summary(row) -> dict[str, Any]:
    location = row["location"] or ""
    remote = bool(row["remote"]) if "remote" in row.keys() else (
        "remote" in location.lower()
    )
    keys = row.keys()
    return {
        "id": row["id"],
        "title": row["title"],
        "company_name": row["company_name"] or row["company"],
        "company_id": row["company_id"],
        "location": location,
        "remote": remote,
        "salary_min": row["salary_min"],
        "salary_max": row["salary_max"],
        "currency": row["salary_currency"] if "salary_currency" in keys else None,
        "salary_min_converted": row["salary_min_converted"] if "salary_min_converted" in keys else None,
        "salary_max_converted": row["salary_max_converted"] if "salary_max_converted" in keys else None,
        "salary_converted_currency": row["salary_converted_currency"] if "salary_converted_currency" in keys else None,
        "score": row["score"],
        "ats_type": row["ats_type"],
        "apply_url": row["apply_url"],
        "status": row["job_status"] if row["job_status"] == "disqualified" else row["app_state"],
        "source": row["source"],
        "discovered_at": row["discovered_at"],
        "posted_at": None,
        "role_type": row["role_type"] if "role_type" in keys else "unknown",
        "day_rate": row["day_rate"] if "day_rate" in keys else None,
        "email_status": row["app_email_status"] if "app_email_status" in keys else None,
        "submitted_at": row["app_submitted_at"] if "app_submitted_at" in keys else None,
    }


_APP_SUBQUERY = """
    SELECT job_id, state, email_status, applied_at, MAX(id) AS latest_id
    FROM applications GROUP BY job_id
"""


@router.get("")
async def list_jobs(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    source: list[str] = Query(default=[]),
    ats_type: str | None = None,
    status: list[str] = Query(default=[]),
    min_score: float | None = None,
    search: str | None = None,
    role_type: str | None = None,
    email_status: str | None = None,
    stage: str | None = None,
    db: DatabaseTracker = Depends(get_db),
):
    conn = db._conn
    conditions = []
    params: list[Any] = []

    if source:
        placeholders = ",".join("?" * len(source))
        conditions.append(f"j.source IN ({placeholders})")
        params.extend(source)
    if ats_type:
        conditions.append("j.ats_type = ?")
        params.append(ats_type)
    if min_score is not None:
        conditions.append("j.score >= ?")
        params.append(min_score)
    if search:
        conditions.append("(j.title LIKE ? OR COALESCE(c.name, j.company) LIKE ?)")
        params.extend([f"%{search}%", f"%{search}%"])
    if status:
        placeholders = ",".join("?" * len(status))
        conditions.append(f"COALESCE(a.state, 'pending') IN ({placeholders})")
        params.extend(status)
    if role_type:
        conditions.append("j.role_type = ?")
        params.append(role_type)
    if email_status:
        conditions.append("a.email_status = ?")
        params.append(email_status)
    if stage and stage in _STAGE_STATES:
        states = _STAGE_STATES[stage]
        placeholders = ",".join("?" * len(states))
        state_clause = f"COALESCE(a.state, 'pending') IN ({placeholders})"
        if stage == "active":
            conditions.append(
                f"({state_clause} OR EXISTS ("
                "SELECT 1 FROM interview_rounds ir WHERE ir.application_id = a.latest_id))"
            )
        else:
            conditions.append(state_clause)
        params.extend(states)

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    count_sql = f"""
        SELECT COUNT(*)
        FROM jobs j
        LEFT JOIN companies c ON j.company_id = c.id
        LEFT JOIN ({_APP_SUBQUERY}) a ON a.job_id = j.id
        {where}
    """
    total = conn.execute(count_sql, params).fetchone()[0]

    offset = (page - 1) * per_page
    rows = conn.execute(
        f"""
        SELECT j.*,
               COALESCE(c.name, j.company) AS company_name,
               COALESCE(a.state, 'pending') AS app_state,
               j.status AS job_status,
               a.email_status AS app_email_status,
               a.applied_at AS app_submitted_at
        FROM jobs j
        LEFT JOIN companies c ON j.company_id = c.id
        LEFT JOIN ({_APP_SUBQUERY}) a ON a.job_id = j.id
        {where}
        ORDER BY j.discovered_at DESC
        LIMIT ? OFFSET ?
        """,
        params + [per_page, offset],
    ).fetchall()

    return {
        "total": total,
        "page": page,
        "items": [_row_to_job_summary(r) for r in rows],
    }


@router.get("/{job_id}")
async def get_job(job_id: int, db: DatabaseTracker = Depends(get_db)):
    conn = db._conn

    row = conn.execute(
        """
        SELECT j.*,
               COALESCE(c.name, j.company) AS company_name,
               COALESCE(a.state, 'pending') AS app_state,
               j.status AS job_status,
               a.id AS app_id,
               a.external_id AS app_external_id,
               a.applied_at AS app_submitted_at,
               a.adapter AS app_adapter
        FROM jobs j
        LEFT JOIN companies c ON j.company_id = c.id
        LEFT JOIN (
            SELECT * FROM applications
            WHERE id = (SELECT MAX(id) FROM applications WHERE job_id = ?)
        ) a ON a.job_id = j.id
        WHERE j.id = ?
        """,
        (job_id, job_id),
    ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="Job not found")

    location = row["location"] or ""
    remote = "remote" in location.lower()

    score_breakdown = None
    if row["score_breakdown"]:
        try:
            score_breakdown = json.loads(row["score_breakdown"])
        except (json.JSONDecodeError, TypeError):
            pass

    company = None
    if row["company_id"]:
        c_row = conn.execute(
            "SELECT * FROM companies WHERE id = ?", (row["company_id"],)
        ).fetchone()
        if c_row:
            company = _company_row_to_dict(c_row, job_count=None)

    application = None
    if row["app_id"]:
        application = {
            "id": row["app_id"],
            "state": row["app_state"],
            "external_id": row["app_external_id"],
            "submitted_at": row["app_submitted_at"],
            "adapter": row["app_adapter"],
        }

    return {
        "id": row["id"],
        "title": row["title"],
        "company_name": row["company_name"],
        "company_id": row["company_id"],
        "location": location,
        "remote": remote,
        "salary_min": row["salary_min"],
        "salary_max": row["salary_max"],
        "currency": row["salary_currency"],
        "salary_min_converted": row["salary_min_converted"],
        "salary_max_converted": row["salary_max_converted"],
        "salary_converted_currency": row["salary_converted_currency"],
        "score": row["score"],
        "ats_type": row["ats_type"],
        "apply_url": row["apply_url"],
        "url": row["url"],
        "source": row["source"],
        "status": row["job_status"] if row["job_status"] == "disqualified" else row["app_state"],
        "description": row["description"],
        "score_breakdown": score_breakdown,
        "discovered_at": row["discovered_at"],
        "posted_at": None,
        "company": company,
        "application": application,
    }


class ScoreOverride(BaseModel):
    fit_score: float
    interview_score: float


@router.put("/{job_id}/score")
def override_job_score(
    job_id: int,
    body: ScoreOverride,
    db: DatabaseTracker = Depends(get_db),
):
    """Override fit_score and interview_score for a job and recalculate final_score.

    Uses the existing interview_weight from the stored breakdown (default 0.7).
    Persists the new scores and returns the updated breakdown.
    """
    row = db.get_job(job_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Job not found")

    fit = max(0.0, min(1.0, body.fit_score))
    interview = max(0.0, min(1.0, body.interview_score))

    existing: dict = {}
    if row["score_breakdown"]:
        try:
            existing = json.loads(row["score_breakdown"])
        except Exception:
            pass

    iw = float(existing.get("interview_weight", 0.7))
    new_final = round(fit * (1.0 - iw) + interview * iw, 2)

    existing.update({
        "fit_score":        fit,
        "interview_score":  interview,
        "final_score":      new_final,
        "interview_weight": round(iw, 2),
        "signals": [
            {
                "name":        "fit_score",
                "value":       round(fit, 2),
                "weight":      round(1.0 - iw, 2),
                "contributed": True,
                "note":        existing.get("fit_reasoning", ""),
            },
            {
                "name":        "interview_score",
                "value":       round(interview, 2),
                "weight":      round(iw, 2),
                "contributed": True,
                "note":        existing.get("llm_reasoning", ""),
            },
        ],
    })
    db.update_job_score(
        job_id, new_final, existing,
        existing.get("status", "active"),
        existing.get("disqualify_reason"),
    )
    return {"score": new_final, "score_breakdown": existing}


@router.post("/{job_id}/prepare")
async def prepare_application(
    job_id: int,
    request: Request,
    background_tasks: BackgroundTasks,
    db: DatabaseTracker = Depends(get_db),
):
    """Prepare an application for a job: fetch form, resolve answers, tailor CV, generate cover letter.

    Creates an application record immediately and runs the full ApplicationRunner pipeline
    in the background. Returns {"state": "pending", "app_id": ...} right away — poll
    GET /api/jobs/{job_id} until status transitions to awaiting_approval / needs_input / failed.
    Returns 409 if the job already has an active (non-terminal) application.
    """
    conn = db._conn

    # Guard: block if there's already a live application for this job
    existing = conn.execute(
        """
        SELECT state FROM applications
        WHERE job_id = ?
        ORDER BY id DESC LIMIT 1
        """,
        (job_id,),
    ).fetchone()
    if existing and existing["state"] not in (None, "rejected", "unknown_ats"):
        raise HTTPException(
            status_code=409,
            detail=f"Job already has an application in state '{existing['state']}'",
        )

    # Guard: per-company cap — check the same limit enforced by the orchestrator
    job_meta = conn.execute(
        "SELECT company, source FROM jobs WHERE id = ?", (job_id,)
    ).fetchone()
    if job_meta:
        _recruiter_sources = DatabaseTracker._RECRUITER_SOURCES
        company = job_meta["company"]
        source = job_meta["source"] or ""
        if company and company.strip() and source not in _recruiter_sources:
            cap_row = conn.execute(
                "SELECT value FROM settings WHERE key = 'limits.max_per_company'"
            ).fetchone()
            import json as _json
            max_per_company: int = _json.loads(cap_row["value"]) if cap_row else 1
            if max_per_company > 0:
                count_row = conn.execute(
                    """
                    SELECT COUNT(*) AS n
                    FROM applications a
                    JOIN jobs j ON a.job_id = j.id
                    WHERE j.company = ?
                      AND a.state IN ('submitted', 'awaiting_approval')
                      AND a.last_updated >= datetime('now', '-30 days')
                    """,
                    (company,),
                ).fetchone()
                existing_count = count_row["n"] if count_row else 0
                if existing_count >= max_per_company:
                    raise HTTPException(
                        status_code=409,
                        detail=f"Per-company cap reached: already have {existing_count} application(s) for '{company}' in the last 30 days (limit={max_per_company})",
                    )

    job_row = conn.execute("SELECT id FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if job_row is None:
        raise HTTPException(status_code=404, detail="Job not found")

    # Create the application row now so the UI can track it immediately
    db.create_application(job_id)
    app_row = conn.execute(
        "SELECT id FROM applications WHERE job_id = ? ORDER BY id DESC LIMIT 1",
        (job_id,),
    ).fetchone()
    app_id = app_row["id"] if app_row else None

    db_path = db.path

    def _run_pipeline():
        import logging
        _log = logging.getLogger("dashboard.prepare")
        try:
            from envoy.config import load_config_from_db
            from envoy.database.tracker import DatabaseTracker as _DBT
            from envoy.candidate.profile import load_profile
            from envoy.application.runner import ApplicationRunner
            from envoy.ats.careerjunction import CareerJunctionATSAdapter
            from envoy.ats.email import EmailATSAdapter
            from envoy.ats.emerge import EmergeATSAdapter
            from envoy.ats.executive_placements import ExecutivePlacementsATSAdapter
            from envoy.ats.pnet import PNetATSAdapter
            from envoy.ats.hire_resolve import HireResolveATSAdapter
            from envoy.ats.peopleperhour import PeoplePerHourATSAdapter
            from envoy.ats.freelancer import FreelancerATSAdapter
            from envoy.ats.indeed import IndeedATSAdapter
            from envoy.ats.twine import TwineATSAdapter
            from envoy.ats.greenhouse import GreenhouseAdapter
            from envoy.ats.lever import LeverATSAdapter
            from envoy.ats.mock_board import MockBoardATSAdapter
            from envoy.ats.smartrecruiters import SmartRecruitersATSAdapter
            from envoy.browser.manager import BrowserManager
            from envoy.llm.client import build_llm_client

            with _DBT(db_path) as _db:
                cfg = load_config_from_db(_db)
                candidate = load_profile(_db)
                if candidate is None:
                    _log.error("prepare job_id=%d: no candidate profile", job_id)
                    return

                llm = build_llm_client()
                browser = BrowserManager(cfg)
                adapters = [
                    MockBoardATSAdapter(),
                    GreenhouseAdapter(),
                    LeverATSAdapter(),
                    SmartRecruitersATSAdapter(browser),
                    CareerJunctionATSAdapter(browser),
                    ExecutivePlacementsATSAdapter(),
                    PNetATSAdapter(),
                    EmergeATSAdapter(browser),
                    HireResolveATSAdapter(),
                    PeoplePerHourATSAdapter(),
                    FreelancerATSAdapter(),
                    TwineATSAdapter(),
                    IndeedATSAdapter(),
                    EmailATSAdapter(),
                ]
                runner = ApplicationRunner(_db, candidate, adapters, llm)
                result = runner.run(job_id)
                _log.info("prepare job_id=%d app_id=%s → %s", job_id, app_id, result)
        except Exception as exc:
            _log.error("prepare job_id=%d failed: %s", job_id, exc, exc_info=True)

    background_tasks.add_task(_run_pipeline)
    return {"state": "pending", "app_id": app_id}


# ------------------------------------------------------------------
# POST /api/jobs/{job_id}/state  (force-set state, create app if needed)
# ------------------------------------------------------------------

class JobSetStateBody(BaseModel):
    new_state: str
    notes: str | None = None


@router.post("/{job_id}/state")
async def set_job_application_state(
    job_id: int,
    body: JobSetStateBody,
    db: DatabaseTracker = Depends(get_db),
):
    """Force-set the application state for a job, creating a bare application if none exists.

    Useful for qualifying/discovered jobs that have no application yet — allows manual
    rejection or state override without running the full prepare pipeline.
    """
    conn = db._conn
    job_row = conn.execute("SELECT id FROM jobs WHERE id = ?", (job_id,)).fetchone()
    if job_row is None:
        raise HTTPException(status_code=404, detail="Job not found")

    # Find most-recent application (any state)
    app_row = conn.execute(
        "SELECT id, state FROM applications WHERE job_id = ? ORDER BY id DESC LIMIT 1",
        (job_id,),
    ).fetchone()

    if app_row is None:
        app_id = db.create_application(job_id)
    else:
        app_id = app_row["id"]

    try:
        db.force_application_state(app_id, body.new_state, body.notes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    return {"id": app_id, "job_id": job_id, "state": body.new_state}


# ------------------------------------------------------------------
# POST /api/jobs/bulk-state  (bulk force-set state across multiple jobs)
# ------------------------------------------------------------------

class BulkStateBody(BaseModel):
    job_ids: list[int]
    new_state: str


@router.post("/bulk-state")
async def bulk_set_job_state(body: BulkStateBody, db: DatabaseTracker = Depends(get_db)):
    conn = db._conn
    results = []
    for job_id in body.job_ids:
        try:
            job_row = conn.execute("SELECT id FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if job_row is None:
                results.append({"id": job_id, "ok": False, "error": "not found"})
                continue
            app_row = conn.execute(
                "SELECT id FROM applications WHERE job_id = ? ORDER BY id DESC LIMIT 1",
                (job_id,),
            ).fetchone()
            app_id = app_row["id"] if app_row else db.create_application(job_id)
            db.force_application_state(app_id, body.new_state)
            results.append({"id": job_id, "ok": True})
        except Exception as exc:
            results.append({"id": job_id, "ok": False, "error": str(exc)})

    succeeded = sum(1 for r in results if r["ok"])
    return {"succeeded": succeeded, "failed": len(results) - succeeded, "results": results}


# ------------------------------------------------------------------
# POST /api/jobs/bulk-delete  (bulk delete multiple jobs)
# ------------------------------------------------------------------

class BulkDeleteBody(BaseModel):
    job_ids: list[int]


@router.post("/bulk-delete")
async def bulk_delete_jobs(body: BulkDeleteBody, db: DatabaseTracker = Depends(get_db)):
    conn = db._conn
    deleted = 0
    for job_id in body.job_ids:
        conn.execute(
            "DELETE FROM email_log WHERE application_id IN (SELECT id FROM applications WHERE job_id = ?)",
            (job_id,),
        )
        conn.execute("DELETE FROM blocked_questions WHERE job_id = ?", (job_id,))
        conn.execute("DELETE FROM applications WHERE job_id = ?", (job_id,))
        conn.execute("UPDATE jobs SET canonical_job_id = NULL WHERE canonical_job_id = ?", (job_id,))
        cur = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
        if cur.rowcount:
            deleted += 1
    conn.commit()
    return {"deleted": deleted}


@router.delete("/{job_id}")
async def delete_job(job_id: int, db: DatabaseTracker = Depends(get_db)):
    conn = db._conn
    # email_log has no cascade from applications — delete manually first
    conn.execute(
        "DELETE FROM email_log WHERE application_id IN (SELECT id FROM applications WHERE job_id = ?)",
        (job_id,),
    )
    # blocked_questions references both jobs and applications
    conn.execute("DELETE FROM blocked_questions WHERE job_id = ?", (job_id,))
    # applications (→ status_history cascades automatically)
    conn.execute("DELETE FROM applications WHERE job_id = ?", (job_id,))
    # canonical_job_id is a self-referential FK on jobs — nullify before delete
    conn.execute("UPDATE jobs SET canonical_job_id = NULL WHERE canonical_job_id = ?", (job_id,))
    # jobs (→ llm_score_cache cascades automatically)
    cur = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
    conn.commit()
    if cur.rowcount == 0:
        raise HTTPException(status_code=404, detail="Job not found")
    return {"deleted": job_id}


def _company_row_to_dict(row, *, job_count: int | None) -> dict[str, Any]:
    from datetime import datetime, timezone, timedelta

    def layoff_risk(flag: int, date_str: str | None) -> str:
        if not flag:
            return "none"
        if not date_str:
            return "old"
        try:
            cutoff = datetime.now(timezone.utc) - timedelta(days=365)
            dt = datetime.fromisoformat(date_str)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return "recent" if dt >= cutoff else "old"
        except ValueError:
            return "old"

    d: dict[str, Any] = {
        "id": row["id"],
        "name": row["name"],
        "domain": row["domain"],
        "glassdoor_rating": row["glassdoor_rating"],
        "glassdoor_ceo_approval": row["glassdoor_ceo_approval"],
        "glassdoor_review_count": row["glassdoor_review_count"],
        "blind_rating": row["blind_rating"],
        "blind_sentiment_summary": row["blind_sentiment_summary"],
        "layoff_flag": bool(row["layoff_flag"]),
        "layoff_date": row["layoff_date"],
        "layoff_size": row["layoff_size"],
        "headcount_trend": row["headcount_trend"],
        "funding_stage": row["funding_stage"],
        "risk_signals": _parse_risk_signals(row["risk_signals"]),
        "total_raised": row["total_raised"],
        "last_funding_date": row["last_funding_date"],
        "eng_salary_p25": row["eng_salary_p25"],
        "eng_salary_p50": row["eng_salary_p50"],
        "eng_salary_p75": row["eng_salary_p75"],
        "equity_typical": row["equity_typical"],
        "bonus_typical": row["bonus_typical"],
        "industry": row["industry"],
        "size_band": row["size_band"],
        "headquarters": row["headquarters"],
        "founded_year": row["founded_year"],
        "description": row["description"],
        "interview_difficulty": row["interview_difficulty"],
        "interview_experience": row["interview_experience"],
        "recruiter_name": row["recruiter_name"],
        "recruiter_email": row["recruiter_email"],
        "recruiter_linkedin": row["recruiter_linkedin"],
        "company_match_score": row["company_match_score"],
        "blacklisted": bool(row["blacklisted"]),
        "previously_applied": bool(row["previously_applied"]),
        "previous_application_outcome": row["previous_application_outcome"],
        "last_refreshed": row["last_refreshed"],
    }
    if job_count is not None:
        d["job_count"] = job_count
    return d
