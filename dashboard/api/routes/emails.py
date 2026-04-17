"""
GET  /api/emails
POST /api/emails/{id}/action
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from envoy.database.tracker import DatabaseTracker
from ..deps import get_db

router = APIRouter()


_ATTENTION_CATEGORIES = ["follow_up_needed", "unknown"]


@router.get("")
async def list_emails(
    application_id: int | None = Query(None),
    category: str | None = Query(None),
    actioned: bool | None = Query(None),
    attention: bool | None = Query(None),
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    db: DatabaseTracker = Depends(get_db),
):
    categories = _ATTENTION_CATEGORIES if attention else None
    offset = (page - 1) * per_page
    total = db.count_email_log(
        application_id=application_id,
        category=category,
        categories=categories,
        actioned=actioned,
    )
    rows = db.get_email_log(
        application_id=application_id,
        category=category,
        categories=categories,
        actioned=actioned,
        limit=per_page,
        offset=offset,
    )
    items = [
        {
            "id": r["id"],
            "message_id": r["message_id"],
            "application_id": r["application_id"],
            "job_title": r["job_title"],
            "company_name": r["company_name"],
            "received_at": r["received_at"],
            "sender": r["sender"],
            "subject": r["subject"],
            "body_snippet": r["body_snippet"],
            "category": r["category"],
            "actioned": bool(r["actioned"]),
        }
        for r in rows
    ]
    return {"total": total, "page": page, "items": items}


@router.post("/{email_id}/action")
async def action_email(email_id: int, db: DatabaseTracker = Depends(get_db)):
    row = db._conn.execute(
        "SELECT id FROM email_log WHERE id = ?", (email_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Email not found")
    db.action_email(email_id)
    return {"id": email_id, "actioned": True}
