"""GET /api/jobs  and  GET /api/jobs/{id}"""

from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query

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
    "applied":    ("submitted", "rejected", "ats_blocked"),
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
    }


_APP_SUBQUERY = """
    SELECT job_id, state, email_status, MAX(id) AS latest_id
    FROM applications GROUP BY job_id
"""


@router.get("")
async def list_jobs(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    source: str | None = None,
    ats_type: str | None = None,
    status: str | None = None,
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
        conditions.append("j.source = ?")
        params.append(source)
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
        conditions.append("COALESCE(a.state, 'pending') = ?")
        params.append(status)
    if role_type:
        conditions.append("j.role_type = ?")
        params.append(role_type)
    if email_status:
        conditions.append("a.email_status = ?")
        params.append(email_status)
    if stage and stage in _STAGE_STATES:
        states = _STAGE_STATES[stage]
        placeholders = ",".join("?" * len(states))
        conditions.append(f"COALESCE(a.state, 'pending') IN ({placeholders})")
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
               a.email_status AS app_email_status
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
        "currency": None,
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
