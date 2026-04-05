"""Job Agent Dashboard — FastAPI entry point.

Run with:
    uvicorn dashboard.api.main:app --reload --port 8000
"""

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from job_agent.database.migration import apply_migration
from job_agent.database.tracker import DatabaseTracker, _DEFAULT_DB
from .routes import applications, companies, jobs, overview


@asynccontextmanager
async def lifespan(app: FastAPI):
    apply_migration(_DEFAULT_DB)
    app.state.db = DatabaseTracker()
    yield
    app.state.db.close()


app = FastAPI(title="Job Agent Dashboard", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(overview.router, prefix="/api/overview")
app.include_router(jobs.router, prefix="/api/jobs")
app.include_router(companies.router, prefix="/api/companies")
app.include_router(applications.router, prefix="/api/applications")
