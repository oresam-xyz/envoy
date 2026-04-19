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


def _company_type(row) -> str | None:
    """Classify company as board | outreach | seeded for display."""
    board_count = row["board_job_count"] if "board_job_count" in row.keys() else 0
    outreach_count = row["outreach_job_count"] if "outreach_job_count" in row.keys() else 0
    job_count = row["job_count"] if "job_count" in row.keys() else 0
    github_org = row["github_org"] if "github_org" in row.keys() else None
    if board_count and board_count > 0:
        return "board"
    if outreach_count and outreach_count > 0:
        return "outreach"
    if not job_count and github_org:
        return "seeded"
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
        "company_type": _company_type(row),
        "job_count": job_count,
        "last_refreshed": row["last_refreshed"],
    }


_COMPANY_SORT_COLS = {"name", "last_refreshed", "company_match_score"}


@router.get("")
async def list_companies(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    search: str | None = None,
    min_rating: float | None = None,
    source_type: str | None = None,
    has_signals: str | None = None,
    sort_by: str = Query("company_match_score"),
    sort_dir: str = Query("desc"),
    enriched: str | None = None,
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
    if source_type == "board":
        conditions.append(
            "EXISTS (SELECT 1 FROM jobs WHERE company_id = c.id AND source != 'outreach')"
        )
    elif source_type == "outreach":
        conditions.append(
            "EXISTS (SELECT 1 FROM jobs WHERE company_id = c.id AND source = 'outreach')"
        )
    elif source_type == "seeded":
        conditions.append(
            "NOT EXISTS (SELECT 1 FROM jobs WHERE company_id = c.id)"
            " AND c.github_org IS NOT NULL AND c.github_org != ''"
        )
    if has_signals == "github":
        conditions.append("c.risk_signals LIKE '%\"source\": \"github\"%'")
    elif has_signals == "gitlab":
        conditions.append("c.risk_signals LIKE '%\"source\": \"gitlab\"%'")
    elif has_signals == "web_search":
        conditions.append("c.risk_signals LIKE '%\"source\": \"web_search\"%'")
    elif has_signals == "any":
        conditions.append(
            "c.risk_signals IS NOT NULL AND c.risk_signals != '[]' AND c.risk_signals != 'null'"
        )
    elif has_signals == "none":
        conditions.append(
            "(c.risk_signals IS NULL OR c.risk_signals = '[]' OR c.risk_signals = 'null')"
        )
    if enriched == "yes":
        conditions.append("c.last_refreshed IS NOT NULL")
    elif enriched == "no":
        conditions.append("c.last_refreshed IS NULL")

    sort_col = sort_by if sort_by in _COMPANY_SORT_COLS else "company_match_score"
    direction = "ASC" if sort_dir.lower() == "asc" else "DESC"
    order_clause = f"ORDER BY c.{sort_col} {direction} NULLS LAST"

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    total = conn.execute(
        f"SELECT COUNT(*) FROM companies c {where}", params
    ).fetchone()[0]

    offset = (page - 1) * per_page
    rows = conn.execute(
        f"""
        SELECT c.*,
               (SELECT COUNT(*) FROM jobs WHERE company_id = c.id) AS job_count,
               (SELECT COUNT(*) FROM jobs WHERE company_id = c.id AND source != 'outreach') AS board_job_count,
               (SELECT COUNT(*) FROM jobs WHERE company_id = c.id AND source = 'outreach') AS outreach_job_count
        FROM companies c
        {where}
        {order_clause}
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
