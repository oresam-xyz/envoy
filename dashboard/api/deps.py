"""FastAPI dependency: provides the shared DatabaseTracker instance."""

from fastapi import Request

from job_agent.database.tracker import DatabaseTracker


def get_db(request: Request) -> DatabaseTracker:
    return request.app.state.db
