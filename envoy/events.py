"""Lightweight event bus for streaming pipeline progress to the dashboard.

The orchestrator sets a module-level emitter at the start of each run. Any
component that wants to emit a live event calls ``emit()`` — it's a no-op if
no run is active (daemon mode, tests, CLI invocations).

Events are written to the ``run_events`` SQLite table so the FastAPI SSE
endpoint can stream them to connected dashboard clients without needing
in-process communication.

A ``LiveLogHandler`` is attached permanently to the root ``envoy`` logger at
import time. It is a no-op when no emitter is active, so it imposes zero cost
outside of a dashboard-triggered run.

Usage::

    from envoy.events import emit
    emit("adapter_complete", {"adapter": "careerjunction", "fetched": 166, "new": 12})
"""
from __future__ import annotations

import json
import logging
import sqlite3
import threading
from pathlib import Path

logger = logging.getLogger("envoy.events")

_lock = threading.Lock()
_emitter: "EventEmitter | None" = None


def set_emitter(emitter: "EventEmitter | None") -> None:
    """Set (or clear) the active emitter. Called by the orchestrator."""
    global _emitter
    with _lock:
        old = _emitter
        _emitter = emitter
    if old is not None:
        old.close()


def emit(event_type: str, payload: dict) -> None:
    """Emit an event. No-op if no run is active."""
    with _lock:
        e = _emitter
    if e is not None:
        e.emit(event_type, payload)


class LiveLogHandler(logging.Handler):
    """Intercepts envoy.* log records and emits them as ``log`` run events.

    Attached permanently to the root ``envoy`` logger at import time.
    No-ops immediately when no emitter is active, so there is zero overhead
    outside of a dashboard-triggered run.
    Uses a thread-local reentrancy guard to prevent infinite recursion if the
    EventEmitter itself logs.
    """

    _guard = threading.local()

    def emit(self, record: logging.LogRecord) -> None:
        # Guard against recursion (EventEmitter logs on failure)
        if getattr(self._guard, "active", False):
            return
        # Skip our own logger to prevent any feedback loop
        if record.name == "envoy.events":
            return
        with _lock:
            e = _emitter
        if e is None:
            return
        self._guard.active = True
        try:
            e.emit("log", {
                "level": record.levelname,
                "logger": record.name,
                "msg": record.getMessage(),
            })
        finally:
            self._guard.active = False


# Attach once at import time — stays for the lifetime of the process.
_live_handler = LiveLogHandler()
_live_handler.setLevel(logging.INFO)
logging.getLogger("envoy").addHandler(_live_handler)


class EventEmitter:
    """Writes run events to the ``run_events`` SQLite table.

    Uses a single persistent connection for the lifetime of the run to avoid
    leaking file descriptors (sqlite3 context manager commits/rolls back the
    transaction but does NOT close the connection).
    """

    def __init__(self, db_path: Path, run_id: int) -> None:
        self._run_id = run_id
        self._conn = sqlite3.connect(str(db_path), check_same_thread=False)
        self._conn.execute("PRAGMA journal_mode=WAL")
        self._write_lock = threading.Lock()

    def emit(self, event_type: str, payload: dict) -> None:
        try:
            with self._write_lock:
                self._conn.execute(
                    "INSERT INTO run_events (run_id, type, payload) VALUES (?, ?, ?)",
                    (self._run_id, event_type, json.dumps(payload)),
                )
                self._conn.commit()
        except Exception as exc:
            logger.debug("EventEmitter: failed to write %r: %s", event_type, exc)

    def close(self) -> None:
        try:
            self._conn.close()
        except Exception:
            pass
