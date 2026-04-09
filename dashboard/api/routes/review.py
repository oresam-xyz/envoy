"""
GET  /api/review          — list pending review items (filterable by ?type=)
GET  /api/review/{id}     — single item with full payload
PUT  /api/review/{id}     — save candidate edits to payload_edited
POST /api/review/{id}/approve — approve; triggers send for outreach_draft/inbound_reply
POST /api/review/{id}/reject  — reject with optional notes
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from envoy.database.tracker import DatabaseTracker
from ..deps import get_db

logger = logging.getLogger("dashboard.review")
router = APIRouter()


class EditPayload(BaseModel):
    payload_edited: dict[str, Any]


class RejectPayload(BaseModel):
    notes: str | None = None


def _row_to_dict(row) -> dict:
    d = dict(row)
    for key in ("payload_original", "payload_edited"):
        if d.get(key):
            try:
                d[key] = json.loads(d[key])
            except (ValueError, TypeError):
                pass
    return d


@router.get("")
async def list_review_items(
    type: str | None = None,
    db: DatabaseTracker = Depends(get_db),
):
    rows = db.get_pending_review_items(type=type)
    return [_row_to_dict(r) for r in rows]


@router.get("/{review_id}")
async def get_review_item(
    review_id: int,
    db: DatabaseTracker = Depends(get_db),
):
    row = db.get_review_item(review_id)
    if not row:
        raise HTTPException(status_code=404, detail="Review item not found")
    return _row_to_dict(row)


@router.put("/{review_id}")
async def save_edit(
    review_id: int,
    body: EditPayload,
    db: DatabaseTracker = Depends(get_db),
):
    row = db.get_review_item(review_id)
    if not row:
        raise HTTPException(status_code=404, detail="Review item not found")
    if row["status"] != "pending":
        raise HTTPException(status_code=400, detail=f"Item already {row['status']}")
    db.update_review_payload_edited(review_id, body.payload_edited)
    return {"ok": True}


@router.post("/{review_id}/approve")
async def approve_item(
    review_id: int,
    db: DatabaseTracker = Depends(get_db),
    request=None,
):
    row = db.get_review_item(review_id)
    if not row:
        raise HTTPException(status_code=404, detail="Review item not found")
    if row["status"] != "pending":
        raise HTTPException(status_code=400, detail=f"Item already {row['status']}")

    item_type = row["type"]

    # Use edited payload if present, else fall back to original
    payload_raw = row["payload_edited"] or row["payload_original"]
    try:
        payload: dict = json.loads(payload_raw) if isinstance(payload_raw, str) else payload_raw
    except (ValueError, TypeError):
        payload = {}

    # Type-specific approval actions
    if item_type in ("outreach_draft", "inbound_reply"):
        _send_email(db, review_id, payload, item_type)

    elif item_type == "outreach_contact":
        entity_id = row["entity_id"]
        entity_table = row["entity_table"]
        confirmed_email = payload.get("found_email") or payload.get("confirmed_email")
        if entity_id and confirmed_email:
            if entity_table == "companies":
                # Contact lookup result — store confirmed email on the company
                db._conn.execute(
                    "UPDATE companies SET recruiter_email = ? WHERE id = ?",
                    (confirmed_email, entity_id),
                )
                db._conn.commit()
            elif entity_table == "outreach_log":
                db._conn.execute(
                    "UPDATE outreach_log SET contact_email = ?, contact_confidence = 1.0 WHERE id = ?",
                    (confirmed_email, entity_id),
                )
                db._conn.commit()

    db.resolve_review_item(review_id, "approved")
    return {"ok": True}


@router.post("/{review_id}/reject")
async def reject_item(
    review_id: int,
    body: RejectPayload = RejectPayload(),
    db: DatabaseTracker = Depends(get_db),
):
    row = db.get_review_item(review_id)
    if not row:
        raise HTTPException(status_code=404, detail="Review item not found")
    if row["status"] != "pending":
        raise HTTPException(status_code=400, detail=f"Item already {row['status']}")

    # Update linked outreach_log to rejected
    if row["entity_table"] == "outreach_log" and row["entity_id"]:
        db.update_outreach_status(row["entity_id"], "rejected")

    db.resolve_review_item(review_id, "rejected", notes=body.notes)
    return {"ok": True}


def _send_email(db: DatabaseTracker, review_id: int, payload: dict, item_type: str) -> None:
    """Send via GmailClient if configured; log warning if not."""
    try:
        from envoy.credentials.store import CredentialsStore
        from envoy.email.gmail_client import GmailClient

        creds = CredentialsStore()
        client_id = creds.get("gmail_client_id")
        client_secret = creds.get("gmail_client_secret")
        refresh_token = creds.get("gmail_refresh_token")

        if not (client_id and client_secret and refresh_token):
            logger.warning("Gmail credentials not configured — review item %d not sent", review_id)
            return

        gmail = GmailClient(
            client_id=client_id,
            client_secret=client_secret,
            refresh_token=refresh_token,
        )

        to_addr = payload.get("to", "")
        subject = payload.get("subject", "")
        body = payload.get("body", "")

        if not to_addr:
            logger.warning("No 'to' address in review item %d payload — skipping send", review_id)
            return

        gmail.send_message(to=to_addr, subject=subject, body=body)

        # Mark outreach_log as sent
        if item_type == "outreach_draft":
            entity_id = db.get_review_item(review_id)
            if entity_id and entity_id["entity_table"] == "outreach_log" and entity_id["entity_id"]:
                db.update_outreach_status(
                    entity_id["entity_id"],
                    "sent",
                    sent_at=datetime.now(timezone.utc).isoformat(),
                )

    except Exception as exc:
        logger.warning("Failed to send email for review item %d: %s", review_id, exc)
