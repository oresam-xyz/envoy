"""GET /api/overview — KPI summary counts."""

from fastapi import APIRouter, Depends

from job_agent.database.tracker import DatabaseTracker
from ..deps import get_db

router = APIRouter()


@router.get("")
def get_overview(db: DatabaseTracker = Depends(get_db)):
    conn = db._conn

    discovered = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
    applied = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state = 'submitted'"
    ).fetchone()[0]
    responses = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE status NOT IN ('discovered', 'applied')"
    ).fetchone()[0]
    interviews = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE status = 'interviewing'"
    ).fetchone()[0]
    blocked_count = conn.execute(
        "SELECT COUNT(*) FROM applications WHERE state = 'needs_input'"
    ).fetchone()[0]

    response_rate = round(responses / applied, 4) if applied else 0.0

    return {
        "discovered": discovered,
        "applied": applied,
        "responses": responses,
        "interviews": interviews,
        "response_rate": response_rate,
        "blocked_count": blocked_count,
    }
