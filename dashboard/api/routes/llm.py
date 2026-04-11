"""LLM status + queue endpoints.

GET  /api/llm/status          — credits flag + queue count
POST /api/llm/credits/clear   — clear the credits-exhausted flag (+ optionally the queue)
GET  /api/llm/queue           — pending LLM tasks (paginated, max 200)
DELETE /api/llm/queue         — discard all pending queue items
DELETE /api/llm/queue/{id}    — discard a single queue item
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from envoy.database.tracker import DatabaseTracker
from ..deps import get_db

router = APIRouter()


@router.get("/status")
def get_llm_status(db: DatabaseTracker = Depends(get_db)):
    """Return Claude API credit status and pending queue count."""
    credits_exhausted = bool(db.get_setting("llm.claude_credits_exhausted", False))
    queue_count = db.get_llm_queue_count()
    return {
        "credits_exhausted": credits_exhausted,
        "queue_count": queue_count,
    }


@router.post("/credits/clear")
def clear_credits_flag(db: DatabaseTracker = Depends(get_db)):
    """Clear the Claude credits-exhausted flag so the next run tries Claude again.

    Optionally pass ``{"clear_queue": true}`` in the body to also discard pending
    queue items (useful when the work is no longer relevant, e.g. after a long gap).
    """
    db.set_setting("llm.claude_credits_exhausted", False)
    return {"ok": True, "message": "Claude credits flag cleared — next orchestrator run will retry Claude."}


@router.get("/queue")
def get_llm_queue(db: DatabaseTracker = Depends(get_db)):
    """Return pending LLM task queue items (max 200, newest first)."""
    items = db.get_llm_queue(status="pending")
    return {"items": items, "count": len(items)}


@router.delete("/queue")
def clear_llm_queue(db: DatabaseTracker = Depends(get_db)):
    """Discard all pending LLM queue items."""
    deleted = db.clear_llm_queue()
    return {"ok": True, "deleted": deleted}


@router.delete("/queue/{task_id}")
def dismiss_llm_task(task_id: int, db: DatabaseTracker = Depends(get_db)):
    """Mark a single LLM queue item as completed (dismisses it from the queue)."""
    db.mark_llm_task_completed(task_id)
    return {"ok": True}
