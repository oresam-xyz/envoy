"""
Job-agent MCP server.

Exposes the job-agent pipeline to a Claude agent via the Model Context Protocol.

Tools
-----
Grading (Claude grades):
  get_job_for_grading        — raw job + candidate context + deterministic signals
  save_grade                 — persist Claude's grading result
  list_unscored_jobs         — jobs that have never been scored (scored_at IS NULL)

Application preparation (Claude prepares):
  get_application_for_approval — full application context: job, form, answers, blocked Qs
  prepare_application          — store Claude-generated cover letter + answers, gate auto-submit

Pipeline triggers:
  run_discovery         — kick off job discovery
  run_scoring           — deterministic disqualifier pass (no LLM; leaves qualifying jobs unscored)
  run_email_monitor     — poll Gmail inbox once for employer responses
  run_cycle             — full orchestrator cycle (or a subset of steps)

Query:
  list_jobs             — list jobs with optional filters
  get_job               — single job detail
  list_applications     — list applications (filters on state or status automatically)
  list_review_queue     — awaiting_approval apps with duplicate detection
  approve_application   — advance awaiting_approval → submitted (manual-submit adapters)
  reject_application    — reject an application (duplicate removal, dismissal, etc.)

Candidate profile:
  setup_candidate_profile   — one-shot onboarding from CV: resume structure + role prefs + search terms

Admin / recovery:
  force_submit_application  — force-submit one awaiting_approval app (bypasses per-source toggle)
  reset_stalled_application — reset a stuck app back to pending for retry

Settings:
  get_settings          — read all settings
  set_setting           — update one setting

Usage
-----
  python -m envoy.mcp.server          # stdio transport (default)
"""

from __future__ import annotations

import asyncio
import logging

from mcp.server.fastmcp import FastMCP

from envoy.mcp._helpers import (
    get_config_and_db,
    get_orchestrator,
    row_to_dict,
    rows_to_list,
)

logger = logging.getLogger("envoy.mcp.server")

mcp = FastMCP("job-agent")

# Joined columns required by row_to_job() / row_to_company() in scoring/utils.py.
# Must match the SELECT in _jobs.py:get_stale_jobs exactly.
_SCORING_JOIN_SQL = """
    SELECT j.*,
           c.glassdoor_rating, c.glassdoor_review_count, c.layoff_flag,
           c.layoff_date, c.layoff_size, c.headcount_trend, c.funding_stage,
           c.last_funding_date, c.eng_salary_p50, c.blacklisted, c.blacklist_reason,
           c.previously_applied, c.previous_application_outcome, c.data_sources,
           c.risk_signals,
           c.id   AS company_obj_id,
           c.name AS company_obj_name,
           c.domain AS company_obj_domain
    FROM jobs j LEFT JOIN companies c ON j.company_id = c.id
    WHERE j.id = ?
"""

# ScoringWeightsConfig fields to include in the grading context
_WEIGHT_FIELDS = (
    "interview_weight",
    "stability", "culture", "compensation", "funding", "web_signals",
    "salary", "recency", "remote", "role_fit",
    "rate_vs_market", "contract_length_score", "extension_likelihood",
    "ir35_penalty", "client_type",
)


# ---------------------------------------------------------------------------
# Grading tools — Option B (Claude grades)
# ---------------------------------------------------------------------------

@mcp.tool()
async def get_job_for_grading(job_id: int) -> dict:
    """Return everything needed to grade a single job.

    Includes the full job row (with company columns), a subset of the candidate
    profile relevant to scoring, the scoring weight config, and the result of
    the deterministic disqualifier checks.

    After reading this, call save_grade() with your scores.
    """
    return await asyncio.to_thread(_get_job_for_grading_sync, job_id)


def _get_job_for_grading_sync(job_id: int) -> dict:
    from envoy.candidate.profile import load_profile
    from envoy.candidate.salary import compute_and_store_floor_conversions, refresh_due
    from envoy.scoring.disqualifiers import check_disqualifiers
    from envoy.scoring.llm_fit import candidate_fit_hash
    from envoy.scoring.utils import row_to_company, row_to_job

    config, db = get_config_and_db()

    row = db._conn.execute(_SCORING_JOIN_SQL, (job_id,)).fetchone()
    if row is None:
        raise ValueError(f"Job {job_id} not found")

    job = row_to_job(row)
    company = row_to_company(row)

    profile = load_profile(db)
    if profile is None:
        raise RuntimeError("No candidate profile configured — set one via the dashboard first")

    # Ensure salary floor conversions are fresh (same check as rescore_stale)
    if refresh_due(db):
        compute_and_store_floor_conversions(profile, db)

    floor_cache = {k: v[0] for k, v in db.get_salary_floor_conversions().items()}
    is_disq, reason = check_disqualifiers(job, company, profile, floor_cache)
    c_hash = candidate_fit_hash(profile, weights=config.scoring.weights)
    weights = config.scoring.weights

    return {
        "job": row_to_dict(row),
        "candidate": {
            "roles": profile.roles,
            "skills": profile.skills,
            "years_of_experience": profile.years_of_experience,
            "role_description": profile.role_description,
            "locations": profile.locations,
            "remote_ok": profile.remote_ok,
            "salary_floor": profile.salary_floor,
            "salary_currency": profile.salary_currency,
            "preferred_day_rate": profile.preferred_day_rate,
            "day_rate_currency": profile.day_rate_currency,
            "ir35_preference": profile.ir35_preference,
        },
        "scoring_weights": {
            field: getattr(weights, field, None) for field in _WEIGHT_FIELDS
        },
        "deterministic": {
            "is_disqualified": is_disq,
            "reason": reason,
        },
        "candidate_hash": c_hash,
    }


@mcp.tool()
async def save_grade(
    job_id: int,
    fit_score: float,
    interview_score: float,
    fit_reasoning: str,
    interview_reasoning: str,
    role_type: str,
    day_rate: int | None = None,
    contract_length: str | None = None,
    inside_ir35: bool | None = None,
    skills: list[str] | None = None,
    disqualified: bool = False,
    disqualify_reason: str | None = None,
) -> dict:
    """Persist a grading result for a job.

    Builds the same score_breakdown format as the LLM scoring pipeline so the
    dashboard renders it identically.

    For disqualified jobs set disqualified=True and provide a disqualify_reason.
    role_type must be one of: permanent, contract, contract_to_hire, unknown.
    fit_score and interview_score are clamped to [0.0, 1.0].
    """
    return await asyncio.to_thread(
        _save_grade_sync,
        job_id, fit_score, interview_score, fit_reasoning, interview_reasoning,
        role_type, day_rate, contract_length, inside_ir35, skills,
        disqualified, disqualify_reason,
    )


def _save_grade_sync(
    job_id: int,
    fit_score: float,
    interview_score: float,
    fit_reasoning: str,
    interview_reasoning: str,
    role_type: str,
    day_rate: int | None,
    contract_length: str | None,
    inside_ir35: bool | None,
    skills: list[str] | None,
    disqualified: bool,
    disqualify_reason: str | None,
) -> dict:
    from envoy.candidate.profile import load_profile
    from envoy.scoring.llm_fit import candidate_fit_hash

    config, db = get_config_and_db()
    profile = load_profile(db)
    if profile is None:
        raise RuntimeError("No candidate profile configured")

    c_hash = candidate_fit_hash(profile, weights=config.scoring.weights)
    iw = float(getattr(config.scoring.weights, "interview_weight", 0.7))

    if disqualified:
        # update_job_score sets is_disqualified=1 only when disqualify_reason is not None.
        # Synthesise a reason if none given to keep the DB consistent.
        reason = disqualify_reason or "agent_grade: no reason provided"
        breakdown = {
            "final_score": 0.0,
            "status": "disqualified",
            "disqualify_reason": reason,
            "llm_reasoning": None,
            "signals": [],
        }
        db.update_job_score(
            job_id, 0.0, breakdown, "disqualified", reason,
            scored_at=True, score_candidate_hash=c_hash,
        )
        return {"saved": True, "job_id": job_id, "final_score": 0.0, "status": "disqualified"}

    fit_score = max(0.0, min(1.0, float(fit_score)))
    interview_score = max(0.0, min(1.0, float(interview_score)))
    final_score = round(fit_score * (1.0 - iw) + interview_score * iw, 4)

    breakdown = {
        "final_score":       final_score,
        "fit_score":         fit_score,
        "interview_score":   interview_score,
        "interview_weight":  round(iw, 2),
        "status":            "active",
        "disqualify_reason": None,
        "llm_reasoning":     interview_reasoning,
        "fit_reasoning":     fit_reasoning,
        "signals": [
            {
                "name":        "fit_score",
                "value":       round(fit_score, 2),
                "weight":      round(1.0 - iw, 2),
                "contributed": True,
                "note":        fit_reasoning,
            },
            {
                "name":        "interview_score",
                "value":       round(interview_score, 2),
                "weight":      round(iw, 2),
                "contributed": True,
                "note":        interview_reasoning,
            },
        ],
    }

    db.update_job_score(
        job_id, final_score, breakdown, "active", None,
        scored_at=True, score_candidate_hash=c_hash,
    )
    db.update_job_role_type(job_id, role_type, day_rate, contract_length, inside_ir35)

    return {"saved": True, "job_id": job_id, "final_score": final_score, "status": "active"}


@mcp.tool()
async def list_unscored_jobs(limit: int = 50) -> list[dict]:
    """Return jobs that have never been scored (scored_at IS NULL).

    Use this to find a batch to grade interactively with get_job_for_grading
    + save_grade.
    """
    def _query():
        _, db = get_config_and_db()
        rows = db._conn.execute(
            "SELECT id, title, company, source, location, remote, salary_min, salary_max, "
            "salary_currency, discovered_at "
            "FROM jobs WHERE scored_at IS NULL AND status != 'disqualified' "
            "ORDER BY discovered_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
        return rows_to_list(rows)

    return await asyncio.to_thread(_query)


# ---------------------------------------------------------------------------
# Pipeline trigger tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def run_discovery(limit: int | None = None) -> dict:
    """Kick off job discovery across all enabled sources.

    Returns {discovered, new, duplicates, companies_created, companies_updated, errors}.
    """
    from envoy.discovery.run import run_discovery as _run_discovery

    config, db = get_config_and_db()
    # Pass None for browser — MCP server has no browser lifecycle
    return await asyncio.to_thread(_run_discovery, config, db, None, limit)


@mcp.tool()
async def run_scoring(force: bool = False) -> dict:
    """Run the full two-pass scoring pipeline.

    Pass 1 (deterministic): disqualifier checks — disqualified jobs are persisted,
    qualifying jobs left with scored_at=NULL.
    Pass 2 (LLM): ClaudeCliClient scores all unscored jobs (up to 50 per call).
    Business hours suppression still applies to the LLM pass.

    Returns {rescored, disqualified, pending_grading, prefiltered, suppressed, failed}.
    Set force=True to re-score all jobs regardless of TTL or candidate hash.
    """
    from envoy.scoring.rescore import rescore_stale, score_unscored_jobs
    from envoy.llm.client import build_scoring_client

    config, db = get_config_and_db()
    result = await asyncio.to_thread(rescore_stale, config, db, force)

    llm_client = build_scoring_client(db=db)
    if llm_client is not None:
        llm_result = await asyncio.to_thread(score_unscored_jobs, config, db, llm_client)
        result["rescored"] = llm_result["rescored"]
        result["failed"] = result.get("failed", 0) + llm_result["failed"]

    return result


@mcp.tool()
async def run_email_monitor() -> dict:
    """Poll the Gmail inbox for employer responses once.

    Classifies incoming emails, links them to application records, persists
    them to email_log, and fires Discord notifications for notable emails
    (interview invites, offers, rejections, scheduling requests).

    Returns {processed: N} where N is the number of messages handled.
    Returns {processed: 0} if credentials are missing or no candidate email
    is configured — never raises.
    """
    def _poll():
        from envoy.email.run import poll_email
        config, db = get_config_and_db()
        results = poll_email(config, db)
        return {"processed": len(results)}

    return await asyncio.to_thread(_poll)


@mcp.tool()
async def run_cycle(steps: list[str] | None = None) -> dict:
    """Run a full orchestrator cycle, or a subset of steps.

    Valid steps: discovery, scoring, email_monitor, apply, retry, pph_notify,
                 hn_contact_lookup, hn_outreach_drafts.
    Omit steps to run everything.

    - "apply"  → _apply_to_candidates (new jobs, subject to daily cap)
    - "retry"  → _retry_needs_input (stalled pending/form_fetched/needs_input, NOT
                  subject to daily cap) + sweep awaiting_approval

    Agent-mode workflow (set scoring.mode = "agent" via set_setting first):
      1. run_discovery()
      2. list_unscored_jobs() → get_job_for_grading() → save_grade()  ← Claude grades
      3. run_cycle(["apply"])
      4. list_applications("awaiting_approval") → approve_application()  ← Claude approves

    When scoring.mode != "agent", the LLM client scores automatically and
    auto_submit_enabled controls whether applications skip the approval gate.

    The orchestrator is initialised lazily on first call — this is expensive
    as it sets up browser automation and all ATS adapters.
    """
    # Translate public aliases to internal stage names.
    _ALIASES = {"apply": "applying", "retry": "retry"}
    orch = get_orchestrator()
    step_set = {_ALIASES.get(s, s) for s in steps} if steps else None
    return await asyncio.to_thread(orch.run_once, step_set)


# ---------------------------------------------------------------------------
# Query tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def list_jobs(
    status: str | None = None,
    min_score: float | None = None,
    limit: int = 50,
) -> list[dict]:
    """List jobs with optional filters.

    status: active | disqualified | discovered
    min_score: filter to jobs scoring at or above this threshold (0.0–1.0)
    """
    def _query():
        _, db = get_config_and_db()
        clauses: list[str] = []
        params: list = []
        if status:
            clauses.append("status = ?")
            params.append(status)
        if min_score is not None:
            clauses.append("score >= ?")
            params.append(min_score)
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        params.append(limit)
        rows = db._conn.execute(
            f"SELECT id, title, company, source, location, remote, score, status, "
            f"disqualify_reason, role_type, salary_min, salary_max, salary_currency, "
            f"discovered_at, scored_at "
            f"FROM jobs {where} "
            f"ORDER BY score DESC NULLS LAST, discovered_at DESC LIMIT ?",
            params,
        ).fetchall()
        return rows_to_list(rows)

    return await asyncio.to_thread(_query)


@mcp.tool()
async def get_job(job_id: int) -> dict:
    """Return the full job row for a given job_id, including score_breakdown."""
    def _fetch():
        _, db = get_config_and_db()
        row = db.get_job(job_id)
        if row is None:
            raise ValueError(f"Job {job_id} not found")
        return row_to_dict(row)

    return await asyncio.to_thread(_fetch)


@mcp.tool()
async def list_applications(status: str | None = None, limit: int = 50) -> list[dict]:
    """List applications joined with job title and company name.

    The `status` parameter accepts either pipeline state values or legacy status
    values and filters against the correct column automatically.

    State values (filter on a.state):
      pending | form_fetched | needs_input | ready_to_submit |
      awaiting_approval | submitted | rejected | unknown_ats | ats_blocked |
      interview_scheduled | assessment_sent | offer_received

    Legacy status values (filter on a.status):
      discovered | applied | rejected | responded | interviewing | offer
    """
    # State values use the `state` column; all others use the legacy `status` column.
    _STATE_VALUES = {
        "pending", "form_fetched", "needs_input", "ready_to_submit",
        "awaiting_approval", "submitted", "unknown_ats", "ats_blocked",
        "interview_scheduled", "assessment_sent", "offer_received",
    }

    def _query():
        _, db = get_config_and_db()
        if status:
            col = "a.state" if status in _STATE_VALUES else "a.status"
            clause = f"WHERE {col} = ?"
            params: list = [status, limit]
        else:
            clause = ""
            params = [limit]
        rows = db._conn.execute(
            f"SELECT a.id, a.job_id, a.status, a.state, a.applied_at, a.last_updated, "
            f"a.adapter_used, a.notes, j.title, j.company, j.source "
            f"FROM applications a JOIN jobs j ON a.job_id = j.id "
            f"{clause} ORDER BY a.last_updated DESC LIMIT ?",
            params,
        ).fetchall()
        return rows_to_list(rows)

    return await asyncio.to_thread(_query)


@mcp.tool()
async def list_review_queue() -> dict:
    """Return the current review queue: applications in awaiting_approval state.

    Includes duplicate detection — apps flagged as duplicates share the same
    (normalised title, source) pair as another app in the queue.  Review
    duplicates before calling prepare_application or reject_application.

    Returns:
      total:      total number of awaiting_approval applications
      queue:      list of app dicts (app_id, job_id, title, company, source,
                  location, remote, score, last_updated, agent_approved_at)
      duplicates: list of {title, source, app_ids} groups where len(app_ids) > 1
    """
    def _query():
        from collections import defaultdict

        _, db = get_config_and_db()
        rows = db._conn.execute(
            """
            SELECT a.id AS app_id, a.job_id, a.last_updated, a.agent_approved_at,
                   j.title, j.source, j.company, j.score, j.location, j.remote
            FROM applications a JOIN jobs j ON a.job_id = j.id
            WHERE a.state = 'awaiting_approval'
            ORDER BY a.id ASC
            """
        ).fetchall()

        queue = [dict(r) for r in rows]

        # Detect cross-job-id duplicates: same normalised title + source
        groups: dict[tuple, list] = defaultdict(list)
        for item in queue:
            key = (item["title"].strip().lower(), item["source"])
            groups[key].append(item["app_id"])

        duplicates = [
            {"title": title, "source": source, "app_ids": ids}
            for (title, source), ids in groups.items()
            if len(ids) > 1
        ]

        return {"total": len(queue), "queue": queue, "duplicates": duplicates}

    return await asyncio.to_thread(_query)


@mcp.tool()
async def reject_application(app_id: int, reason: str | None = None) -> dict:
    """Reject an application, removing it from the active pipeline.

    Valid from states: awaiting_approval, pending, form_fetched,
    ready_to_submit, unknown_ats, ats_blocked.

    Typical use-cases:
    - Removing a cross-job-id duplicate (same role, two job IDs from the same board)
    - Dismissing a role that is no longer relevant after review
    - Clearing errored / blocked applications that cannot be retried

    Returns {rejected, application_id} or {error} on invalid transition.
    """
    def _reject():
        _, db = get_config_and_db()
        try:
            db.update_application_state(app_id, "rejected")
            db.update_application_status(
                app_id, "rejected",
                notes=reason or "rejected via MCP review",
            )
            return {"rejected": True, "application_id": app_id}
        except ValueError as exc:
            return {"rejected": False, "application_id": app_id, "error": str(exc)}

    return await asyncio.to_thread(_reject)


@mcp.tool()
async def approve_application(app_id: int) -> dict:
    """Advance an awaiting_approval application to submitted.

    Returns {approved, application_id} on success or {error} on invalid transition.
    """
    def _approve():
        _, db = get_config_and_db()
        try:
            db.update_application_state(app_id, "submitted")
            return {"approved": True, "application_id": app_id}
        except ValueError as exc:
            return {"approved": False, "application_id": app_id, "error": str(exc)}

    return await asyncio.to_thread(_approve)


# ---------------------------------------------------------------------------
# Application preparation tools — Phase 12 (MCP-first pipeline)
# ---------------------------------------------------------------------------

@mcp.tool()
async def get_application_for_approval(app_id: int) -> dict:
    """Return everything needed to prepare a single awaiting_approval application.

    Includes the full job + company data, the candidate profile subset relevant
    to writing a cover letter and answering form questions, the form spec, the
    deterministic answers already resolved, blocked questions still needing
    answers, and any portfolio items.

    After reading this, generate a cover letter and fill any blocked questions,
    then call prepare_application() to store the content and gate auto-submit.
    """
    return await asyncio.to_thread(_get_application_for_approval_sync, app_id)


def _get_application_for_approval_sync(app_id: int) -> dict:
    import json as _json

    _, db = get_config_and_db()

    app_row = db.get_application(app_id)
    if app_row is None:
        raise ValueError(f"Application {app_id} not found")

    job_row = db._conn.execute(_SCORING_JOIN_SQL, (app_row["job_id"],)).fetchone()
    if job_row is None:
        raise ValueError(f"Job {app_row['job_id']} not found for application {app_id}")

    from envoy.candidate.profile import load_profile

    profile = load_profile(db)
    if profile is None:
        raise RuntimeError("No candidate profile configured — set one via the dashboard first")

    # Parse submitted_form_json to extract form spec + resolved answers
    submitted_form_raw = app_row["submitted_form_json"] if "submitted_form_json" in app_row.keys() else None
    form_spec = None
    answers = []
    if submitted_form_raw:
        try:
            form_data = _json.loads(submitted_form_raw) if isinstance(submitted_form_raw, str) else submitted_form_raw
            form_spec = form_data.get("form_spec")
            answers = form_data.get("answers", [])
        except (TypeError, ValueError):
            pass

    # Blocked questions for this application
    blocked_rows = db._conn.execute(
        "SELECT question_label, field_type, required, options_json, suggested_answer "
        "FROM blocked_questions WHERE application_id = ? AND status = 'pending'",
        (app_id,),
    ).fetchall()
    blocked_questions = [dict(r) for r in blocked_rows]

    # Portfolio items
    portfolio_rows = db._conn.execute(
        "SELECT id, title, description, url, tech_stack, role, favorite "
        "FROM portfolio_items ORDER BY favorite DESC",
    ).fetchall()
    portfolio_items = [dict(r) for r in portfolio_rows]

    return {
        "application": row_to_dict(app_row),
        "job": row_to_dict(job_row),
        "candidate": {
            "first_name":          profile.first_name,
            "last_name":           profile.last_name,
            "preferred_name":      profile.preferred_name,
            "email":               profile.email,
            "phone":               profile.phone,
            "current_title":       profile.current_title,
            "current_company":     profile.current_company,
            "years_of_experience": profile.years_of_experience,
            "roles":               profile.roles,
            "skills":              profile.skills,
            "role_description":    profile.role_description,
            "linkedin_url":        profile.linkedin_url,
            "github_url":          profile.github_url,
            "locations":           profile.locations,
            "remote_ok":           profile.remote_ok,
        },
        "form_spec":          form_spec,
        "answers":            answers,
        "blocked_questions":  blocked_questions,
        "cover_letter":       app_row["cover_letter"] if "cover_letter" in app_row.keys() else None,
        "portfolio_items":    portfolio_items,
    }


@mcp.tool()
async def prepare_application(
    app_id: int,
    cover_letter: str,
    answer_overrides: dict | None = None,
) -> dict:
    """Store Claude-generated content for an application and gate auto-submit.

    Sets cover_letter on the application record and marks agent_approved_at so
    the background sweep can proceed.  Optionally resolves blocked questions
    supplied in answer_overrides (mapping question name → answer text).

    The application state stays at awaiting_approval.  On the next
    run_cycle --steps applying, the sweep will pick up this application and
    submit it (for auto-submit adapters where auto_submit_enabled is on).

    For non-auto-submit adapters (Upwork, Indeed), use approve_application()
    after manually submitting externally to mark the state as submitted.

    Args:
        app_id:           The application to prepare.
        cover_letter:     The generated cover letter or freelance proposal text.
        answer_overrides: Optional dict mapping form field name → answer text for
                          previously-blocked questions Claude has now answered.

    Returns {prepared, application_id} or {error} if the app is in a wrong state.
    """
    return await asyncio.to_thread(_prepare_application_sync, app_id, cover_letter, answer_overrides)


def _prepare_application_sync(
    app_id: int,
    cover_letter: str,
    answer_overrides: dict | None,
) -> dict:
    _, db = get_config_and_db()

    app_row = db.get_application(app_id)
    if app_row is None:
        return {"prepared": False, "application_id": app_id, "error": "Application not found"}
    if app_row["state"] != "awaiting_approval":
        return {
            "prepared": False,
            "application_id": app_id,
            "error": f"Application is in state '{app_row['state']}', expected awaiting_approval",
        }

    # Store the cover letter
    db._conn.execute(
        "UPDATE applications SET cover_letter = ? WHERE id = ?",
        (cover_letter, app_id),
    )

    # Resolve any blocked questions Claude has answered
    if answer_overrides:
        from datetime import datetime, timezone as _tz
        now = datetime.now(_tz.utc).isoformat()
        for field_name, answer_text in answer_overrides.items():
            db._conn.execute(
                "UPDATE blocked_questions SET resolved_answer = ?, status = 'resolved', resolved_at = ? "
                "WHERE application_id = ? AND question_label = ?",
                (str(answer_text), now, app_id, field_name),
            )

    db._conn.commit()

    # Gate the auto-submit sweep
    db.set_agent_approved(app_id)

    return {"prepared": True, "application_id": app_id}


# ---------------------------------------------------------------------------
# Logs / run history tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def get_logs(
    min_level: str = "WARNING",
    limit: int = 50,
    logger_filter: str | None = None,
) -> list[dict]:
    """Return recent application log entries from ~/.envoy/logs/agent.log.

    Reads the tail of the structured JSON log file and returns entries at or
    above min_level, most-recent last.

    Args:
        min_level:     Minimum log level to include: DEBUG | INFO | WARNING | ERROR | CRITICAL
                       Default is WARNING (returns WARNING + ERROR + CRITICAL).
        limit:         Maximum number of entries to return (default 50).
        logger_filter: Optional substring filter on the logger name field,
                       e.g. "orchestrator" or "ats" to narrow results.

    Each entry contains: timestamp, level, logger, message, and optionally
    phase, action, job_id, exc_info (traceback — first 500 chars only).
    """
    def _read():
        import json as _json
        from pathlib import Path

        _LEVELS = {"DEBUG": 10, "INFO": 20, "WARNING": 30, "ERROR": 40, "CRITICAL": 50}
        min_val = _LEVELS.get(min_level.upper(), 30)

        log_path = Path.home() / ".envoy" / "logs" / "agent.log"
        if not log_path.exists():
            return []

        # Read last 512 KB — enough for hundreds of structured log lines
        chunk_size = 512 * 1024
        with open(log_path, "rb") as fh:
            fh.seek(0, 2)
            file_size = fh.tell()
            start = max(0, file_size - chunk_size)
            fh.seek(start)
            raw = fh.read().decode("utf-8", errors="replace")

        lines = raw.splitlines()
        # If we started mid-line, drop the first (partial) line
        if start > 0 and lines:
            lines = lines[1:]

        results = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entry = _json.loads(line)
            except Exception:
                continue
            if _LEVELS.get(entry.get("level", ""), 0) < min_val:
                continue
            if logger_filter and logger_filter not in entry.get("logger", ""):
                continue
            # Truncate exc_info to keep responses manageable
            if "exc_info" in entry and entry["exc_info"]:
                entry["exc_info"] = entry["exc_info"][:500]
            results.append(entry)

        # Return the most recent `limit` entries (already in chronological order)
        return results[-limit:]

    return await asyncio.to_thread(_read)


@mcp.tool()
async def get_recent_runs(limit: int = 10) -> list[dict]:
    """Return recent orchestrator pipeline runs with status, errors, and stage timings.

    Each entry includes:
      - id, started_at, completed_at, status (completed | failed | interrupted | running)
      - steps: subset of stages requested (None = full cycle)
      - summary: per-stage job/app counts returned by the orchestrator
      - errors: list of error strings recorded during the run
      - stage_timings: dict of stage → elapsed seconds

    Useful for standup reports and diagnosing pipeline failures.
    """
    def _query():
        import json as _json

        _, db = get_config_and_db()
        rows = db._conn.execute(
            "SELECT id, started_at, completed_at, status, current_stage, cycle_number, "
            "summary_json, stage_timings_json, errors_json, steps_json "
            "FROM orchestrator_runs ORDER BY started_at DESC LIMIT ?",
            (limit,),
        ).fetchall()

        results = []
        for row in rows:
            d = dict(row)
            for field in ("summary_json", "stage_timings_json", "errors_json", "steps_json"):
                raw = d.pop(field, None)
                key = field.replace("_json", "")
                if raw:
                    try:
                        d[key] = _json.loads(raw)
                    except Exception:
                        d[key] = raw
                else:
                    d[key] = None
            results.append(d)
        return results

    return await asyncio.to_thread(_query)


# ---------------------------------------------------------------------------
# Settings tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def force_submit_application(app_id: int) -> dict:
    """Force-submit a single awaiting_approval application, bypassing per-source
    auto_submit settings and the global auto_submit_enabled toggle.

    Use this when the normal sweep is blocked (per-source toggle off, or you want
    to debug why a specific application is not being submitted).

    Returns {"result": "submitted" | "awaiting_approval" | "skipped" | "error",
             "app_id": app_id} — "awaiting_approval" means get_form() or submit()
    failed transiently; "skipped" means the adapter does not support auto-submit;
    "error" means an unexpected exception occurred (see "error" key for message).
    """
    orch = get_orchestrator()
    return await asyncio.to_thread(orch.force_submit_application, app_id)


@mcp.tool()
async def reset_stalled_application(app_id: int) -> dict:
    """Reset a stalled application back to 'pending' so the retry loop can reprocess it.

    Accepted source states: form_fetched, needs_input, unknown_ats, ats_blocked.
    Rejects apps already in terminal states (submitted, rejected, offer_received) or
    in pending/ready_to_submit/awaiting_approval (not stalled — use run_cycle instead).

    Use this when an application is stuck and cannot be advanced by run_cycle alone,
    e.g. after a browser crash left it at form_fetched, or after dismissing an ats_blocked
    item that you want to retry fresh.
    """
    _RESETTABLE = frozenset({"form_fetched", "needs_input", "unknown_ats", "ats_blocked"})

    def _reset():
        _, db = get_config_and_db()
        row = db.get_application(app_id)
        if row is None:
            return {"reset": False, "app_id": app_id, "error": f"Application {app_id} not found"}
        current = row["state"] or "pending"
        if current not in _RESETTABLE:
            return {
                "reset": False,
                "app_id": app_id,
                "error": f"Cannot reset from state {current!r} — only {sorted(_RESETTABLE)} are resettable",
            }
        db._conn.execute("UPDATE applications SET state = 'pending' WHERE id = ?", (app_id,))
        db._conn.commit()
        return {"reset": True, "app_id": app_id, "previous_state": current, "new_state": "pending"}

    return await asyncio.to_thread(_reset)


@mcp.tool()
async def setup_candidate_profile(
    structured: dict,
    role_description: str,
    extracted: dict,
    search_terms: list[str],
) -> dict:
    """One-shot candidate onboarding from a CV — replaces all three LLM-powered steps.

    In agent mode the LLM client is disabled.  Claude should call this tool after
    reading the CV and synthesising all outputs in a single pass.

    How to use
    ----------
    1. Fetch the resume PDF text:
         - Read profile.resume_path from get_settings() or GET /api/profile
         - Extract text with pdfplumber (or read the raw file bytes and parse)
    2. From the text, produce all four arguments below and call this tool once.

    Arguments
    ---------
    structured : dict
        Parsed resume.  Schema:
        {
          "name": str, "title": str, "email": str,
          "phone": str|null, "location": str|null,   # location = "City, Country"
          "portfolio_url": str|null, "summary": str,
          "experience": [
            {"company": str, "role": str,
             "start": str,           # month/year, e.g. "Mar 2023"
             "end": str|null,        # null = current role
             "context": str|null, "bullets": [str]}
          ],
          "education": [
            {"degree": str, "institution": str, "year": str|null}
          ]
        }
        Rules: copy text verbatim; start/end are month+year only; education = formal
        qualifications only (degrees, diplomas, accredited certs).

    role_description : str
        2-5 sentence paragraph synthesised from the CV describing the candidate's
        target roles, seniority, stack, remote preference, and what they want to avoid.
        This is stored as profile.role_description and shown to the scoring system.

    extracted : dict
        Preferences parsed from role_description.  Schema:
        {
          "remote_preference": "remote_only"|"remote_first"|"hybrid"|"on_site"|"flexible"|null,
          "locations":         [str],   # preferred cities/regions
          "employment_types":  [str],   # "permanent"|"contract"|"contract_to_hire"|"freelance"
          "skills":            [str],   # tech stack mentioned
          "salary_floor":      int|null,
          "ir35_preference":   "outside_only"|"either"|null,
          "seniority":         str|null
        }

    search_terms : list[str]
        10-25 job-board query titles (not technologies).  Cover the candidate's explicit
        roles, resume titles, synonyms, specialist titles inferred from stack, and both
        base and senior variants if 3+ years experience.

    Returns
    -------
    {"saved": true, "profile_fields_updated": [...]}
    """
    return await asyncio.to_thread(
        _setup_candidate_profile_sync, structured, role_description, extracted, search_terms
    )


def _setup_candidate_profile_sync(
    structured: dict,
    role_description: str,
    extracted: dict,
    search_terms: list[str],
) -> dict:
    from pydantic import ValidationError

    from envoy.candidate.profile import CandidateProfile, load_profile, save_profile
    from envoy.resume.extractor import map_to_profile_fields

    _, db = get_config_and_db()
    existing_raw = db.load_candidate_profile() or {}

    # --- 1. Education filter (same rules as extract_structure()) ---
    _QUAL_KEYWORDS = (
        "certificate", "certification", "diploma", "degree", "bachelor", "master",
        "honours", "phd", "doctorate", "matric", "bsc", "ba ", "bcom", "beng",
    )
    _INSTITUTION_KEYWORDS = (
        "university", "college", "institute", "academy", "school",
        "microsoft", "google", "aws", "coursera", "comptia", "think 360",
    )
    cleaned_education = []
    for entry in structured.get("education") or []:
        degree = (entry.get("degree") or "").strip()
        institution = (entry.get("institution") or "").strip()
        if not degree or degree.startswith("("):
            continue
        if institution and "." in institution and " " not in institution.split(".")[0]:
            continue
        has_qual = any(k in degree.lower() for k in _QUAL_KEYWORDS)
        has_inst = any(k in institution.lower() for k in _INSTITUTION_KEYWORDS)
        if not has_qual and not has_inst:
            continue
        cleaned_education.append(entry)
    structured = {**structured, "education": cleaned_education}

    # --- 2. Save resume structure ---
    db.save_resume_structured(structured)

    # --- 3. Build profile updates from resume via map_to_profile_fields ---
    profile = load_profile(db)
    resume_path = (profile.resume_path if profile else None) or existing_raw.get("resume_path")
    profile_updates = map_to_profile_fields(
        structured,
        existing_profile=existing_raw,
        resume_path=resume_path,
    )

    # --- 4. Overlay role_description ---
    profile_updates["role_description"] = role_description.strip()

    # --- 5. Overlay extracted preferences (always write — these come from the description) ---
    remote_pref = extracted.get("remote_preference")
    if remote_pref is not None:
        profile_updates["remote_ok"] = remote_pref != "on_site"

    if extracted.get("locations"):
        profile_updates["locations"] = list(extracted["locations"])

    if extracted.get("employment_types"):
        profile_updates["role_types"] = list(extracted["employment_types"])

    if extracted.get("salary_floor"):
        profile_updates["salary_floor"] = int(extracted["salary_floor"])

    if extracted.get("ir35_preference"):
        profile_updates["ir35_preference"] = extracted["ir35_preference"]

    # Merge skills (union with existing)
    if extracted.get("skills"):
        existing_skills = set(existing_raw.get("skills") or [])
        merged_skills = list(existing_skills | set(extracted["skills"]))
        profile_updates["skills"] = merged_skills

    # --- 6. Search terms → roles (always override) ---
    if search_terms:
        profile_updates["roles"] = list(search_terms)

    # --- 7. Save merged profile ---
    merged = {**existing_raw, **profile_updates}
    try:
        merged_profile = CandidateProfile.model_validate(merged)
        save_profile(db, merged_profile)
    except ValidationError as exc:
        logger.warning("setup_candidate_profile: profile merge failed: %s", exc)
        profile_updates = {}

    return {"saved": True, "profile_fields_updated": sorted(profile_updates.keys())}


@mcp.tool()
async def get_settings() -> dict:
    """Return all pipeline settings (scoring weights, limits, source toggles)."""
    _, db = get_config_and_db()
    return await asyncio.to_thread(db.get_settings)


@mcp.tool()
async def set_setting(key: str, value: str | int | float | bool | None) -> dict:
    """Update a single pipeline setting by key.

    Example keys: scoring.weights.interview_weight, limits.min_match_score,
                  discovery.sources.remoteok
    """
    _, db = get_config_and_db()
    await asyncio.to_thread(db.set_setting, key, value)
    return {"key": key, "value": value}
