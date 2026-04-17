"""Orchestrator status, trigger, log, and event-stream endpoints."""

import asyncio
import json
import sqlite3
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse

from envoy.database.tracker import DatabaseTracker
from ..deps import get_db

router = APIRouter()

_LOG_FILE = Path.home() / ".envoy" / "logs" / "agent.log"


def _run_cycle_in_thread(db_path: Path, steps: list[str] | None = None) -> None:
    """Run one orchestrator cycle (or a subset of stages) in a background thread.

    Creates its own DatabaseTracker so it doesn't share the dashboard's
    connection (both use WAL mode — concurrent access is safe).
    """
    from envoy.config import load_config_from_db
    from envoy.database.tracker import DatabaseTracker
    from envoy.orchestrator import Orchestrator, _cancel_event

    _cancel_event.clear()  # reset any prior stop request before the new run starts
    with DatabaseTracker(db_path) as db:
        config = load_config_from_db(db)
        Orchestrator(config, db).run_once(steps=set(steps) if steps else None)


@router.get("/status")
def get_status(db: DatabaseTracker = Depends(get_db)) -> dict:
    """Return current orchestrator run state + recent run history."""
    try:
        return db.get_orchestrator_status()
    except Exception:
        return {
            "is_running": False,
            "current": None,
            "last_completed": None,
            "recent_runs": [],
        }


_VALID_STEPS = frozenset({
    "discovery", "scoring", "email_monitor", "pph_notify",
    "hn_contact_lookup", "hn_outreach_drafts",
    "retry", "applying", "offerzen",
})


@router.post("/run")
def trigger_run(
    background_tasks: BackgroundTasks,
    steps: str | None = Query(default=None, description="Comma-separated stage names to run (omit for full cycle)"),
    db: DatabaseTracker = Depends(get_db),
) -> JSONResponse:
    """Trigger one orchestrator cycle in the background.

    Pass ``?steps=scoring`` to run only specific stages.
    Returns 409 if a cycle is already running.
    """
    try:
        status = db.get_orchestrator_status()
        if status.get("is_running"):
            # Block full-cycle requests and any targeted run whose steps overlap
            # with what's already running. Non-overlapping targeted runs are fine.
            current_steps = status.get("current", {}).get("steps")  # None = full cycle
            requested_steps = set(steps.split(",")) if steps else None
            if requested_steps is None or current_steps is None:
                # Either side is a full cycle — block to avoid conflicts
                return JSONResponse(
                    {"accepted": False, "reason": "already_running"},
                    status_code=409,
                )
            if requested_steps & set(current_steps):
                return JSONResponse(
                    {"accepted": False, "reason": "already_running"},
                    status_code=409,
                )
    except Exception:
        pass  # table may not exist yet — allow the run

    steps_list: list[str] | None = None
    if steps:
        steps_list = [s.strip() for s in steps.split(",") if s.strip() in _VALID_STEPS]
        if not steps_list:
            return JSONResponse(
                {"accepted": False, "reason": "invalid_steps"},
                status_code=422,
            )

    background_tasks.add_task(_run_cycle_in_thread, db.path, steps_list)
    return JSONResponse({"accepted": True, "steps": steps_list}, status_code=202)


@router.post("/stop")
def stop_run(db: DatabaseTracker = Depends(get_db)) -> dict:
    """Signal a running orchestrator cycle to stop between stages.

    Sets the module-level cancel event so the running thread exits cleanly
    after its current stage completes. Also marks any stuck 'running' DB rows
    as 'interrupted' as a safety net for cycles that were killed externally.
    """
    from envoy.orchestrator import _cancel_event
    _cancel_event.set()
    cleared = db.mark_interrupted_runs()
    return {"cleared": cleared, "stopped": True}


@router.get("/stream")
async def stream_events(
    request: Request,
    db: DatabaseTracker = Depends(get_db),
) -> StreamingResponse:
    """Server-sent events stream of pipeline run events.

    Polls the ``run_events`` table every 500 ms and pushes new rows as
    ``data:`` lines. The browser's ``EventSource`` API reconnects automatically
    and sends the ``Last-Event-ID`` header, so clients never miss events.
    """
    db_path = db.path

    # Honour Last-Event-ID for transparent reconnection.
    # On a fresh connect (no header / id=0) skip to the last 200 events so we
    # don't replay thousands of historical rows and freeze the browser.
    raw_cursor = request.headers.get("last-event-id", "0")
    try:
        initial_cursor = int(raw_cursor)
    except (ValueError, TypeError):
        initial_cursor = 0

    if initial_cursor == 0:
        try:
            conn = sqlite3.connect(str(db_path))
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT COALESCE(MAX(id) - 200, 0) AS start FROM run_events"
            ).fetchone()
            conn.close()
            initial_cursor = row["start"] if row else 0
        except Exception:
            pass

    async def generate():
        cursor = initial_cursor
        while True:
            if await request.is_disconnected():
                break
            try:
                conn = sqlite3.connect(str(db_path))
                conn.execute("PRAGMA journal_mode=WAL")
                conn.row_factory = sqlite3.Row
                rows = conn.execute(
                    "SELECT id, run_id, type, payload, ts FROM run_events "
                    "WHERE id > ? ORDER BY id LIMIT 50",
                    (cursor,),
                ).fetchall()
                conn.close()
                for row in rows:
                    cursor = row["id"]
                    data = json.dumps({
                        "id": row["id"],
                        "run_id": row["run_id"],
                        "type": row["type"],
                        "payload": json.loads(row["payload"]),
                        "ts": row["ts"],
                    })
                    yield f"id: {row['id']}\ndata: {data}\n\n"
            except Exception:
                pass
            await asyncio.sleep(0.5)

    return StreamingResponse(
        generate(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",  # disable nginx buffering
        },
    )


@router.get("/logs")
def get_logs(
    since: str | None = Query(default=None, description="ISO timestamp — return only entries at or after this time"),
    limit: int = Query(default=300, le=2000),
) -> dict:
    """Return recent structured log entries from the agent log file.

    Reads the last chunk of the rotating log file, parses JSON lines, and
    optionally filters to entries at or after `since` (ISO timestamp string).
    Useful for showing live run output alongside the pipeline flow view.
    """
    if not _LOG_FILE.exists():
        return {"entries": [], "file_exists": False}

    try:
        # Read last ~4000 lines to cover even large runs without loading the whole file
        with _LOG_FILE.open("r", encoding="utf-8", errors="replace") as f:
            lines = f.readlines()

        entries = []
        for raw in lines[-4000:]:
            raw = raw.strip()
            if not raw:
                continue
            try:
                entries.append(json.loads(raw))
            except Exception:
                continue

        if since:
            entries = [e for e in entries if e.get("timestamp", "") >= since]

        return {"entries": entries[-limit:], "file_exists": True}
    except Exception as exc:
        return {"entries": [], "file_exists": True, "error": str(exc)}
