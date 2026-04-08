"""GET /api/companies  and  GET /api/companies/{id}"""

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


def _summary(row, job_count: int) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "domain": row["domain"],
        "glassdoor_rating": row["glassdoor_rating"],
        "glassdoor_review_count": row["glassdoor_review_count"],
        "layoff_flag": bool(row["layoff_flag"]),
        "layoff_date": row["layoff_date"],
        "headcount_trend": row["headcount_trend"],
        "funding_stage": row["funding_stage"],
        "risk_signals": _parse_risk_signals(row["risk_signals"]),
        "eng_salary_p50": row["eng_salary_p50"],
        "company_match_score": row["company_match_score"],
        "job_count": job_count,
        "last_refreshed": row["last_refreshed"],
    }


@router.get("")
async def list_companies(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    search: str | None = None,
    min_rating: float | None = None,
    db: DatabaseTracker = Depends(get_db),
):
    conn = db._conn
    conditions: list[str] = []
    params: list[Any] = []

    if search:
        conditions.append("(c.name LIKE ? OR c.domain LIKE ?)")
        params.extend([f"%{search}%", f"%{search}%"])
    if min_rating is not None:
        conditions.append("c.glassdoor_rating >= ?")
        params.append(min_rating)

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    total = conn.execute(
        f"SELECT COUNT(*) FROM companies c {where}", params
    ).fetchone()[0]

    offset = (page - 1) * per_page
    rows = conn.execute(
        f"""
        SELECT c.*,
               (SELECT COUNT(*) FROM jobs WHERE company_id = c.id) AS job_count
        FROM companies c
        {where}
        ORDER BY c.company_match_score DESC NULLS LAST, c.name ASC
        LIMIT ? OFFSET ?
        """,
        params + [per_page, offset],
    ).fetchall()

    return {
        "total": total,
        "page": page,
        "items": [_summary(r, r["job_count"]) for r in rows],
    }


@router.get("/{company_id}")
async def get_company(company_id: int, db: DatabaseTracker = Depends(get_db)):
    conn = db._conn
    row = conn.execute(
        "SELECT * FROM companies WHERE id = ?", (company_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Company not found")

    job_count = conn.execute(
        "SELECT COUNT(*) FROM jobs WHERE company_id = ?", (company_id,)
    ).fetchone()[0]

    job_rows = conn.execute(
        """
        SELECT j.id, j.title, j.score,
               COALESCE(a.state, 'pending') AS app_state
        FROM jobs j
        LEFT JOIN (
            SELECT job_id, state FROM applications
            WHERE id IN (SELECT MAX(id) FROM applications GROUP BY job_id)
        ) a ON a.job_id = j.id
        WHERE j.company_id = ?
        ORDER BY j.score DESC NULLS LAST
        """,
        (company_id,),
    ).fetchall()

    jobs = [
        {"id": r["id"], "title": r["title"], "score": r["score"], "status": r["app_state"]}
        for r in job_rows
    ]

    from .jobs import _company_row_to_dict

    detail = _company_row_to_dict(row, job_count=job_count)
    detail["jobs"] = jobs
    return detail
