"""LLM queue endpoints.

GET    /api/llm/queue        — pending LLM tasks (paginated, max 200)
DELETE /api/llm/queue        — discard all pending queue items
DELETE /api/llm/queue/{id}   — discard a single queue item
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from envoy.database.tracker import DatabaseTracker
from ..deps import get_db

router = APIRouter()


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
