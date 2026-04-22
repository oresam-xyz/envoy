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


def _attach_original_email(db: DatabaseTracker, item: dict) -> dict:
    if item.get("type") != "inbound_reply":
        return item
    payload = item.get("payload_original") or {}
    email_log_id = payload.get("email_log_id")
    if not email_log_id:
        return item
    row = db._conn.execute(
        "SELECT sender, subject, body_snippet FROM email_log WHERE id = ?",
        (int(email_log_id),),
    ).fetchone()
    if row:
        item["original_email"] = {
            "sender": row["sender"],
            "subject": row["subject"],
            "body_snippet": row["body_snippet"] or "",
        }
    return item


@router.get("")
async def list_review_items(
    type: str | None = None,
    db: DatabaseTracker = Depends(get_db),
):
    rows = db.get_pending_review_items(type=type)
    return [_attach_original_email(db, _row_to_dict(r)) for r in rows]


@router.get("/{review_id}")
async def get_review_item(
    review_id: int,
    db: DatabaseTracker = Depends(get_db),
):
    row = db.get_review_item(review_id)
    if not row:
        raise HTTPException(status_code=404, detail="Review item not found")
    return _attach_original_email(db, _row_to_dict(row))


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
    if item_type in ("outreach_draft", "inbound_reply", "outreach_reply_draft"):
        _send_email(db, review_id, payload, item_type)
    elif item_type == "ats_blocked":
        app_id = payload.get("app_id")
        if app_id:
            target = db.reset_application_from_blocked(int(app_id))
            if target is None:
                raise HTTPException(
                    status_code=400,
                    detail="Cannot retry — no blocked_from_state recorded for this application",
                )
    elif item_type == "submit_failed":
        app_id = payload.get("app_id")
        if app_id:
            db.reset_submit_failed(int(app_id))
    elif item_type == "system_alert":
        db.resolve_review_item(review_id, "resolved")
        return {"ok": True}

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

    # Dismissing an ats_blocked or submit_failed item rejects the linked application
    # so it doesn't remain stuck with no dashboard surface.
    if row["type"] in ("ats_blocked", "submit_failed") and row["entity_table"] == "applications" and row["entity_id"]:
        try:
            db.update_application_state(int(row["entity_id"]), "rejected")
        except Exception:
            logger.warning(
                "%s dismiss: could not reject app_id=%s", row["type"], row["entity_id"]
            )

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

        to_addr    = payload.get("to", "")
        subject    = payload.get("subject", "")
        body       = payload.get("body", "")
        from_addr  = payload.get("from_address")   # set for outreach drafts, None for HN drafts
        app_id     = payload.get("app_id")         # set for outreach drafts only
        in_reply_to = payload.get("in_reply_to_message_id")  # set for inbound_reply items
        thread_id   = payload.get("thread_id")               # set for inbound_reply items

        if not to_addr:
            logger.warning("No 'to' address in review item %d payload — skipping send", review_id)
            return

        # Duplicate / reply-exists send guard.
        # Checks two signals before sending an outreach_draft:
        #  1. DB: have we already sent to this address (handles concurrent-cycle race)?
        #  2. Gmail: does the thread (or any message from this sender) already have a reply?
        #     Prevents re-sending when the contact already responded but the DB is stale.
        if item_type == "outreach_draft":
            if db.has_sent_outreach_to(to_addr):
                logger.warning(
                    "Duplicate send blocked for review item %d — already sent outreach to %s",
                    review_id, to_addr,
                )
                return
            try:
                # Prefer a precise thread check when we have the thread_id stored.
                outreach_row = db.get_review_item(review_id)
                stored_thread_id = None
                if outreach_row and outreach_row["entity_table"] == "outreach_log" and outreach_row["entity_id"]:
                    ol = db._conn.execute(
                        "SELECT gmail_thread_id FROM outreach_log WHERE id = ?",
                        (outreach_row["entity_id"],),
                    ).fetchone()
                    if ol:
                        stored_thread_id = ol["gmail_thread_id"]

                has_reply = (
                    gmail.thread_has_reply(stored_thread_id)
                    if stored_thread_id
                    else gmail.has_reply_from(to_addr)
                )
                if has_reply:
                    logger.warning(
                        "Send blocked for review item %d — existing reply from %s",
                        review_id, to_addr,
                    )
                    return
            except Exception as exc:
                logger.warning(
                    "Gmail reply-check failed for review item %d (%s): %s — proceeding with send",
                    review_id, to_addr, exc,
                )

        resume_path = payload.get("resume_path")

        if in_reply_to and thread_id:
            # inbound_reply: send as a threaded reply so it appears in the recruiter's thread
            gmail.send_reply(
                to=to_addr,
                subject=subject,
                body=body,
                thread_id=thread_id,
                in_reply_to_message_id=in_reply_to,
                resume_path=resume_path,
            )
        else:
            _msg_id, _thread_id = gmail.send_message(to=to_addr, subject=subject, body=body, from_address=from_addr, resume_path=resume_path)

        # Mark outreach_log as sent
        if item_type == "outreach_draft":
            entity_id = db.get_review_item(review_id)
            if entity_id and entity_id["entity_table"] == "outreach_log" and entity_id["entity_id"]:
                db.update_outreach_status(
                    entity_id["entity_id"],
                    "sent",
                    sent_at=datetime.now(timezone.utc).isoformat(),
                    gmail_thread_id=_thread_id or None,
                )

        # Advance synthetic outreach application to submitted
        if app_id:
            try:
                db.update_application_state(int(app_id), "submitted")
            except Exception:
                logger.warning(
                    "Could not advance outreach application %s to submitted", app_id
                )

    except Exception as exc:
        logger.warning("Failed to send email for review item %d: %s", review_id, exc)
