"""Job Agent Dashboard — FastAPI entry point.

Run with:
    uvicorn dashboard.api.main:app --reload --port 8000
"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from envoy.config import load_config, load_config_from_db
from envoy.database.migration import apply_migration, apply_llm_queue_migration
from envoy.database.tracker import DatabaseTracker, _DEFAULT_DB
from .routes import applications, companies, credentials as credentials_router, emails, jobs, llm as llm_router, oauth as oauth_router, orchestrator as orchestrator_router, overview, profile, review as review_router, settings as settings_router, target_companies as target_companies_router, util as util_router
from .routes.profile import portfolio_router


@asynccontextmanager
async def lifespan(app: FastAPI):
    apply_migration(_DEFAULT_DB)
    apply_llm_queue_migration(_DEFAULT_DB)
    db = DatabaseTracker()
    app.state.db = db
    # Seed all config.yaml settings to DB on first run (INSERT OR IGNORE).
    # After seeding, the DB is the live source of truth — config.yaml is not read again.
    try:
        config = load_config()
        db.seed_settings_from_config(config)
    except FileNotFoundError:
        pass  # No config.yaml present — DB settings or defaults will be used
    app.state.config = load_config_from_db(db)
    # Clean up any orphaned 'running' rows left by a previous process crash
    db.mark_interrupted_runs()
    yield
    db.close()


app = FastAPI(title="Job Agent Dashboard", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(overview.router,          prefix="/api/overview")
app.include_router(jobs.router,              prefix="/api/jobs")
app.include_router(companies.router,         prefix="/api/companies")
app.include_router(applications.router,      prefix="/api/applications")
app.include_router(profile.router,           prefix="/api/profile")
app.include_router(portfolio_router,         prefix="/api/portfolio")
app.include_router(settings_router.router,   prefix="/api/settings")
app.include_router(credentials_router.router, prefix="/api/credentials")
app.include_router(emails.router,            prefix="/api/emails")
app.include_router(review_router.router,     prefix="/api/review")
app.include_router(llm_router.router,          prefix="/api/llm")
app.include_router(orchestrator_router.router, prefix="/api/orchestrator")
app.include_router(target_companies_router.router, prefix="/api/target-companies")
app.include_router(oauth_router.router,           prefix="/api/oauth")
app.include_router(util_router.router,            prefix="/api/util")

# Serve built Vue SPA — must come after all API routes
_DIST = Path(__file__).parent.parent / "frontend" / "dist"
if _DIST.exists():
    app.mount("/assets", StaticFiles(directory=_DIST / "assets"), name="assets")

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str):
        return FileResponse(_DIST / "index.html")
