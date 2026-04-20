"""
Shared state management and serialisation utilities for the MCP server.

Keeps all lazy-init logic here so server.py stays focused on tool definitions.
"""

from __future__ import annotations

import json
import sqlite3
from typing import Any

# ---------------------------------------------------------------------------
# Lazy singleton state — avoids expensive imports at server startup
# ---------------------------------------------------------------------------

_state: dict = {"config": None, "db": None, "orchestrator": None}

# ---------------------------------------------------------------------------
# SQLite Row → JSON-serialisable dict
# ---------------------------------------------------------------------------

_JSON_COLS = frozenset({
    "score_breakdown",
    "raw_json",
    "tags",
    "risk_signals",
    "submitted_form_json",
    "tailored_cv_json",
    "quality_grades_json",
})


def row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    """Convert a sqlite3.Row to a plain JSON-serialisable dict.

    - Columns in _JSON_COLS are decoded from JSON strings to Python objects.
    - ``inside_ir35`` INTEGER (0/1/NULL) is cast to bool | None.
    - All other values are returned as-is.
    """
    d: dict[str, Any] = {}
    for key in row.keys():
        val = row[key]
        if key in _JSON_COLS and isinstance(val, str):
            try:
                val = json.loads(val)
            except (json.JSONDecodeError, TypeError):
                pass
        elif key == "inside_ir35" and val is not None:
            val = bool(val)
        d[key] = val
    return d


def rows_to_list(rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
    return [row_to_dict(r) for r in rows]


# ---------------------------------------------------------------------------
# Bootstrap helpers
# ---------------------------------------------------------------------------

def get_config_and_db():
    """Return (config, db), initialising lazily on first call."""
    if _state["config"] is None:
        from envoy.config import load_config
        from envoy.database.tracker import DatabaseTracker
        config = load_config("config.yaml")
        db = DatabaseTracker()
        _state["config"] = config
        _state["db"] = db
    return _state["config"], _state["db"]


def get_gmail_client():
    """Return a GmailClient built from CredentialsStore."""
    from envoy.credentials.store import CredentialsStore
    from envoy.email.gmail_client import GmailClient
    creds = CredentialsStore()
    return GmailClient(
        creds.get("gmail_client_id"),
        creds.get("gmail_client_secret"),
        creds.get("gmail_refresh_token"),
    )


def get_calendar_client():
    """Return a GoogleCalendarClient built from CredentialsStore (reuses Gmail OAuth creds)."""
    from envoy.credentials.store import CredentialsStore
    from envoy.calendar.client import GoogleCalendarClient
    creds = CredentialsStore()
    return GoogleCalendarClient(
        creds.get("gmail_client_id"),
        creds.get("gmail_client_secret"),
        creds.get("gmail_refresh_token"),
    )


def get_orchestrator():
    """Return an Orchestrator, constructing it once on first call.

    Expensive: sets up browser manager + all ATS adapters. Only call this
    from run_cycle — never from query or grading tools.
    """
    if _state["orchestrator"] is None:
        from envoy.orchestrator import Orchestrator
        from envoy.credentials.store import CredentialsStore
        config, db = get_config_and_db()
        _state["orchestrator"] = Orchestrator(config, db, CredentialsStore())
    return _state["orchestrator"]
