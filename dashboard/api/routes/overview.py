"""GET /api/overview — KPI summary counts."""

import json

from fastapi import APIRouter, Depends

from envoy.database.tracker import DatabaseTracker
from ..deps import get_db

router = APIRouter()


@router.get("")
def get_overview(db: DatabaseTracker = Depends(get_db)):
    conn = db._conn

    discovered = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    applied = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state NOT IN ('pending', 'form_fetched', 'needs_input', 'ready_to_submit')"
    ).fetchone()[0]
    interviews = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state = 'interview_scheduled'"
    ).fetchone()[0]
    offers = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state = 'offer_received'"
    ).fetchone()[0]
    rejections = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state = 'rejected'"
    ).fetchone()[0]
    blocked_count = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state = 'needs_input'"
    ).fetchone()[0]

    # needs_attention: unactioned emails that require candidate review
    try:
        needs_attention = conn.execute(
            "SELECT COUNT(*) FROM email_log WHERE category IN ('follow_up_needed', 'unknown') AND actioned = 0"
        ).fetchone()[0]
    except Exception:
        needs_attention = 0

    responses = interviews + offers  # backwards compat
    response_rate = round(responses / applied, 4) if applied else 0.0

    # Profile completeness warnings — surfaced as banner alerts in the dashboard
    profile_warnings: list[str] = []
    try:
        row = conn.execute(
            "SELECT data_json FROM candidate_profile LIMIT 1"
        ).fetchone()
        if row is None:
            profile_warnings.append("skills_not_configured")
        else:
            data = json.loads(row["data_json"] or "{}")
            if not data.get("skills") and not data.get("roles"):
                profile_warnings.append("skills_not_configured")
    except Exception:
        pass  # table may not exist yet

    return {
        "discovered": discovered,
        "applied": applied,
        "responses": responses,
        "interviews": interviews,
        "offers": offers,
        "rejections": rejections,
        "response_rate": response_rate,
        "blocked_count": blocked_count,
        "needs_attention": needs_attention,
        "profile_warnings": profile_warnings,
    }
