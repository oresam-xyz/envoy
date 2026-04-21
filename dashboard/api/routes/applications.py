"""
GET  /api/applications
GET  /api/applications/blocked
POST /api/applications/{id}/resolve
POST /api/applications/{id}/approve
POST /api/applications/{id}/reject
POST /api/applications/{id}/retry
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from envoy.database.tracker import DatabaseTracker
from ..deps import get_db

router = APIRouter()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ------------------------------------------------------------------
# GET /api/applications
# ------------------------------------------------------------------

@router.get("")
async def list_applications(
    page: int = Query(1, ge=1),
    per_page: int = Query(50, ge=1, le=200),
    state: str | None = None,
    exclude_rejected: bool = Query(True),
    db: DatabaseTracker = Depends(get_db),
):
    conn = db._conn
    conditions: list[str] = []
    params: list[Any] = []

    if state:
        conditions.append("COALESCE(a.state, 'pending') = ?")
        params.append(state)
    elif exclude_rejected:
        conditions.append("COALESCE(a.state, 'pending') != 'rejected'")

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    total = conn.execute(
        f"""
        SELECT COUNT(*)
        FROM applications a
        LEFT JOIN jobs j ON a.job_id = j.id
        {where}
        """,
        params,
    ).fetchone()[0]

    offset = (page - 1) * per_page
    rows = conn.execute(
        f"""
        SELECT a.id, a.job_id, a.state, a.external_id, a.applied_at,
               a.adapter, a.status, a.email_status, a.last_email_at,
               j.title AS job_title,
               COALESCE(c.name, j.company) AS company_name
        FROM applications a
        LEFT JOIN jobs j ON a.job_id = j.id
        LEFT JOIN companies c ON j.company_id = c.id
        {where}
        ORDER BY a.id DESC
        LIMIT ? OFFSET ?
        """,
        params + [per_page, offset],
    ).fetchall()

    items = [
        {
            "id": r["id"],
            "job_id": r["job_id"],
            "job_title": r["job_title"],
            "company_name": r["company_name"],
            "state": r["state"] or "pending",
            "adapter": r["adapter"],
            "external_id": r["external_id"],
            "submitted_at": r["applied_at"],
            "email_status": r["email_status"],
            "last_email_at": r["last_email_at"],
        }
        for r in rows
    ]
    return {"total": total, "page": page, "items": items}


# ------------------------------------------------------------------
# GET /api/applications/blocked
# ------------------------------------------------------------------

@router.get("/blocked")
async def get_blocked(db: DatabaseTracker = Depends(get_db)):
    conn = db._conn

    rows = conn.execute(
        """
        SELECT a.id AS app_id,
               j.title AS job_title,
               COALESCE(c.name, j.company) AS company_name,
               bq.id AS bq_id,
               bq.question_label,
               bq.field_type,
               bq.required,
               bq.options_json,
               bq.suggested_answer,
               bq.status AS bq_status,
               bq.reasoning
        FROM applications a
        LEFT JOIN jobs j ON a.job_id = j.id
        LEFT JOIN companies c ON j.company_id = c.id
        JOIN blocked_questions bq ON bq.application_id = a.id
        WHERE a.state = 'needs_input' AND bq.status = 'pending'
        ORDER BY a.id ASC, bq.id ASC
        """
    ).fetchall()

    # Group by application
    apps: dict[int, dict[str, Any]] = {}
    for r in rows:
        aid = r["app_id"]
        if aid not in apps:
            apps[aid] = {
                "id": aid,
                "job_title": r["job_title"],
                "company_name": r["company_name"],
                "blocked_questions": [],
            }
        options: list[dict] = []
        if r["options_json"]:
            try:
                raw_options = json.loads(r["options_json"])
                # options_json may be list[str] or list[{label,value}]
                for opt in raw_options:
                    if isinstance(opt, str):
                        options.append({"label": opt, "value": opt})
                    else:
                        options.append(opt)
            except (json.JSONDecodeError, TypeError):
                pass

        apps[aid]["blocked_questions"].append(
            {
                "id": r["bq_id"],
                "question_label": r["question_label"],
                "field_type": r["field_type"],
                "required": bool(r["required"]),
                "options": options,
                "suggested_answer": r["suggested_answer"],
                "status": r["bq_status"],
                "reasoning": r["reasoning"],
            }
        )

    # Pending approval (Phase 4g — manual mode)
    approval_rows = conn.execute(
        """
        SELECT a.id, a.job_id,
               j.title AS job_title,
               j.apply_url,
               j.ats_type,
               COALESCE(c.name, j.company) AS company_name
        FROM applications a
        LEFT JOIN jobs j ON a.job_id = j.id
        LEFT JOIN companies c ON j.company_id = c.id
        WHERE a.state = 'awaiting_approval'
        ORDER BY a.id ASC
        """
    ).fetchall()

    pending_approval = [
        {
            "id": r["id"],
            "job_id": r["job_id"],
            "job_title": r["job_title"],
            "company_name": r["company_name"],
            "ats_type": r["ats_type"],
            "apply_url": r["apply_url"],
        }
        for r in approval_rows
    ]

    # Unknown ATS — no adapter matched apply_url
    unknown_ats_rows = conn.execute(
        """
        SELECT a.id, a.job_id, a.notes,
               j.title AS job_title,
               COALESCE(c.name, j.company) AS company_name,
               j.apply_url, j.score
        FROM applications a
        LEFT JOIN jobs j ON a.job_id = j.id
        LEFT JOIN companies c ON j.company_id = c.id
        WHERE a.state = 'unknown_ats'
        ORDER BY j.score DESC
        """
    ).fetchall()

    def _parse_redirect_domain(notes: str | None) -> str | None:
        if notes and notes.startswith("cj_redirect:"):
            return notes.split(":", 1)[1]
        return None

    unknown_ats = [
        {
            "id": r["id"],
            "job_id": r["job_id"],
            "job_title": r["job_title"],
            "company_name": r["company_name"],
            "apply_url": r["apply_url"],
            "score": r["score"],
            "redirect_domain": _parse_redirect_domain(r["notes"]),
        }
        for r in unknown_ats_rows
    ]

    return {
        "blocked": list(apps.values()),
        "pending_approval": pending_approval,
        "unknown_ats": unknown_ats,
    }


# ------------------------------------------------------------------
# POST /api/applications/{id}/dismiss  (unknown_ats → rejected)
# ------------------------------------------------------------------

class DismissBody(BaseModel):
    notes: str | None = None


@router.post("/{app_id}/dismiss")
async def dismiss_unknown_ats(
    app_id: int,
    body: DismissBody,
    db: DatabaseTracker = Depends(get_db),
):
    """Dismiss an unknown_ats application — transitions to rejected."""
    conn = db._conn
    row = conn.execute(
        "SELECT id, state FROM applications WHERE id = ?", (app_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    if (row["state"] or "pending") != "unknown_ats":
        raise HTTPException(
            status_code=400,
            detail=f"Application is in state '{row['state']}', not 'unknown_ats'",
        )
    db.update_application_state(app_id, "rejected")
    if body.notes:
        conn.execute(
            "UPDATE applications SET notes = ? WHERE id = ?", (body.notes, app_id)
        )
        conn.commit()
    return {"state": "rejected"}


# ------------------------------------------------------------------
# POST /api/applications/{id}/resolve
# ------------------------------------------------------------------

class AnswerItem(BaseModel):
    blocked_question_id: int
    answer: str
    action: Literal["accept", "edit", "skip"]


class ResolveBody(BaseModel):
    answers: list[AnswerItem]


@router.post("/{app_id}/resolve")
async def resolve_application(
    app_id: int,
    body: ResolveBody,
    db: DatabaseTracker = Depends(get_db),
):
    conn = db._conn

    # Validate application exists and is in needs_input state
    app_row = conn.execute(
        "SELECT id, state FROM applications WHERE id = ?", (app_id,)
    ).fetchone()
    if app_row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    if (app_row["state"] or "pending") != "needs_input":
        raise HTTPException(
            status_code=400,
            detail=f"Application is in state '{app_row['state']}', not 'needs_input'",
        )

    now = _now()

    for item in body.answers:
        bq = conn.execute(
            "SELECT * FROM blocked_questions WHERE id = ? AND application_id = ?",
            (item.blocked_question_id, app_id),
        ).fetchone()
        if bq is None:
            raise HTTPException(
                status_code=404,
                detail=f"Blocked question {item.blocked_question_id} not found for this application",
            )

        if item.action == "skip":
            if bq["required"]:
                raise HTTPException(
                    status_code=400,
                    detail=f"Cannot skip required question {item.blocked_question_id}",
                )
            conn.execute(
                "UPDATE blocked_questions SET status = 'skipped', resolved_at = ? WHERE id = ?",
                (now, item.blocked_question_id),
            )
        else:
            # accept or edit — normalize via LLM if available, else use raw
            normalized = _normalize(item.answer, bq["field_type"])
            conn.execute(
                """
                UPDATE blocked_questions
                SET resolved_answer = ?, resolved_at = ?, status = 'resolved'
                WHERE id = ?
                """,
                (normalized, now, item.blocked_question_id),
            )

    conn.commit()

    # Check if all required blocked questions are resolved or skipped
    pending_required = conn.execute(
        """
        SELECT COUNT(*) FROM blocked_questions
        WHERE application_id = ? AND required = 1 AND status = 'pending'
        """,
        (app_id,),
    ).fetchone()[0]

    if pending_required == 0:
        try:
            db.update_application_state(app_id, "ready_to_submit")
        except ValueError:
            pass  # already in a later state

    remaining = conn.execute(
        """
        SELECT COUNT(*) FROM blocked_questions
        WHERE application_id = ? AND required = 1 AND status = 'pending'
        """,
        (app_id,),
    ).fetchone()[0]

    updated_app = conn.execute(
        "SELECT state FROM applications WHERE id = ?", (app_id,)
    ).fetchone()

    return {
        "state": updated_app["state"] if updated_app else "ready_to_submit",
        "remaining_blocked": remaining,
    }


# ------------------------------------------------------------------
# POST /api/applications/{id}/approve
# POST /api/applications/{id}/reject
# ------------------------------------------------------------------

class RejectBody(BaseModel):
    notes: str | None = None


def _submit_single(db_path: Any, app_id: int) -> str:
    """Run submit_awaiting_approval for one app in a worker thread."""
    from envoy.database.tracker import DatabaseTracker as _DT
    from envoy.config import load_config_from_db
    from envoy.orchestrator import Orchestrator

    with _DT(db_path) as _db:
        config = load_config_from_db(_db)
        orch = Orchestrator(config, _db)
        return orch.submit_awaiting_approval(app_id)


@router.post("/{app_id}/approve")
async def approve_application(
    app_id: int,
    background_tasks: BackgroundTasks,
    db: DatabaseTracker = Depends(get_db),
):
    """Queue an ATS submission for a prepped application (awaiting_approval → submitted).

    Returns immediately with {"state": "pending"} — the actual submission (which may
    involve reCAPTCHA solving or Playwright and can take 30-120s) runs in the background.
    The frontend should poll or refresh after a delay to see the final state.
    """
    conn = db._conn
    row = conn.execute(
        "SELECT id, state FROM applications WHERE id = ?", (app_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    if (row["state"] or "pending") != "awaiting_approval":
        raise HTTPException(
            status_code=400,
            detail=f"Application is in state '{row['state']}', not 'awaiting_approval'",
        )

    from envoy.database.tracker import _DEFAULT_DB
    background_tasks.add_task(_submit_single, _DEFAULT_DB, app_id)
    return {"state": "pending"}


@router.post("/{app_id}/mark-applied")
async def mark_application_applied(
    app_id: int,
    db: DatabaseTracker = Depends(get_db),
):
    """Directly mark an awaiting_approval application as submitted (manual apply path).

    Used when auto_submit_enabled is off — the user applied manually via the Apply URL
    and clicks "MARK AS APPLIED" to record it without re-triggering the ATS adapter.
    """
    conn = db._conn
    row = conn.execute(
        "SELECT id, state FROM applications WHERE id = ?", (app_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    if (row["state"] or "pending") != "awaiting_approval":
        raise HTTPException(
            status_code=400,
            detail=f"Application is in state '{row['state']}', not 'awaiting_approval'",
        )
    db.update_application_state(app_id, "submitted")
    return {"state": "submitted"}


@router.post("/{app_id}/reject")
async def reject_application(
    app_id: int,
    body: RejectBody,
    db: DatabaseTracker = Depends(get_db),
):
    """Reject an application that is awaiting approval or blocked on missing answers."""
    conn = db._conn
    row = conn.execute(
        "SELECT id, state FROM applications WHERE id = ?", (app_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    if (row["state"] or "pending") not in ("awaiting_approval", "needs_input"):
        raise HTTPException(
            status_code=400,
            detail=f"Application is in state '{row['state']}', expected awaiting_approval or needs_input",
        )
    db.update_application_state(app_id, "rejected")
    if body.notes:
        conn.execute(
            "UPDATE applications SET status = 'rejected' WHERE id = ?", (app_id,)
        )
        conn.commit()
    return {"state": "rejected"}


# ------------------------------------------------------------------
# POST /api/applications/{id}/state  (manual state override)
# ------------------------------------------------------------------

class SetStateBody(BaseModel):
    new_state: str
    notes: str | None = None


@router.post("/{app_id}/state")
async def set_application_state(
    app_id: int,
    body: SetStateBody,
    db: DatabaseTracker = Depends(get_db),
):
    """Force-set an application to any valid state, bypassing the DAG.

    Used for manual corrections from the dashboard. Writes to status_history.
    """
    row = db._conn.execute(
        "SELECT id FROM applications WHERE id = ?", (app_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    try:
        db.force_application_state(app_id, body.new_state, body.notes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return {"id": app_id, "state": body.new_state}


# ------------------------------------------------------------------
# Interview rounds CRUD  /api/applications/{id}/interview-rounds
# ------------------------------------------------------------------

class InterviewRoundBody(BaseModel):
    round_number: int = 1
    interview_type: str | None = None
    scheduled_at: str | None = None
    interviewer_name: str | None = None
    interviewer_role: str | None = None
    status: str = "scheduled"
    outcome: str | None = None
    feedback: str | None = None


def _round_to_dict(row: Any) -> dict:
    return {
        "id": row["id"],
        "application_id": row["application_id"],
        "round_number": row["round_number"],
        "interview_type": row["interview_type"],
        "scheduled_at": row["scheduled_at"],
        "interviewer_name": row["interviewer_name"],
        "interviewer_role": row["interviewer_role"],
        "status": row["status"],
        "outcome": row["outcome"],
        "feedback": row["feedback"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


@router.get("/{app_id}/interview-rounds")
async def list_interview_rounds(app_id: int, db: DatabaseTracker = Depends(get_db)):
    row = db._conn.execute(
        "SELECT id FROM applications WHERE id = ?", (app_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    rounds = db.get_interview_rounds(app_id)
    return [_round_to_dict(r) for r in rounds]


@router.post("/{app_id}/interview-rounds")
async def create_interview_round(
    app_id: int,
    body: InterviewRoundBody,
    db: DatabaseTracker = Depends(get_db),
):
    row = db._conn.execute(
        "SELECT id FROM applications WHERE id = ?", (app_id,)
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    round_id = db.save_interview_round(app_id, body.model_dump())
    created = db._conn.execute(
        "SELECT * FROM interview_rounds WHERE id = ?", (round_id,)
    ).fetchone()
    return _round_to_dict(created)


@router.put("/{app_id}/interview-rounds/{round_id}")
async def update_interview_round(
    app_id: int,
    round_id: int,
    body: InterviewRoundBody,
    db: DatabaseTracker = Depends(get_db),
):
    row = db._conn.execute(
        "SELECT id FROM interview_rounds WHERE id = ? AND application_id = ?",
        (round_id, app_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Interview round not found")
    db.update_interview_round(round_id, body.model_dump(exclude_unset=True))
    updated = db._conn.execute(
        "SELECT * FROM interview_rounds WHERE id = ?", (round_id,)
    ).fetchone()
    return _round_to_dict(updated)


@router.delete("/{app_id}/interview-rounds/{round_id}")
async def delete_interview_round(
    app_id: int,
    round_id: int,
    db: DatabaseTracker = Depends(get_db),
):
    row = db._conn.execute(
        "SELECT id FROM interview_rounds WHERE id = ? AND application_id = ?",
        (round_id, app_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="Interview round not found")
    db.delete_interview_round(round_id)
    return {"ok": True}


# ------------------------------------------------------------------
# POST /api/applications/{id}/retry  (ats_blocked → blocked_from_state)
# ------------------------------------------------------------------

@router.post("/{app_id}/retry")
async def retry_blocked_application(
    app_id: int,
    db: DatabaseTracker = Depends(get_db),
):
    """Reset an ats_blocked or submit_failed application so it can be re-queued."""
    row = db.get_application(app_id)
    if row is None:
        raise HTTPException(status_code=404, detail="Application not found")
    state = row["state"] or "pending"
    if state == "submit_failed":
        db.reset_submit_failed(app_id)
        return {"ok": True, "reset_to": "awaiting_approval"}
    if state != "ats_blocked":
        raise HTTPException(
            status_code=400,
            detail=f"Application is in state '{state}', not 'ats_blocked' or 'submit_failed'",
        )
    target = db.reset_application_from_blocked(app_id)
    if target is None:
        raise HTTPException(
            status_code=400,
            detail="No blocked_from_state recorded — cannot retry",
        )
    return {"ok": True, "reset_to": target}


# ------------------------------------------------------------------
# GET /api/applications/{id}/cv.pdf
# ------------------------------------------------------------------

@router.get("/{app_id}/cv.pdf")
async def get_application_cv(app_id: int, db: DatabaseTracker = Depends(get_db)):
    row = db._conn.execute(
        "SELECT tailored_cv_json FROM applications WHERE id = ?", (app_id,)
    ).fetchone()
    if row is None or not row["tailored_cv_json"]:
        raise HTTPException(status_code=404, detail="No tailored CV for this application")

    tailored_cv = json.loads(row["tailored_cv_json"])

    from envoy.candidate.profile import load_profile
    profile = load_profile(db)
    photo_path = profile.photo_path if profile else None

    # Build filename from candidate name e.g. "Samuel_ORegan_CV.pdf"
    if profile and (profile.first_name or profile.last_name):
        first = (profile.first_name or "").strip().replace(" ", "_")
        last = (profile.last_name or "").strip().replace(" ", "_").replace("'", "")
        filename = f"{first}_{last}_CV.pdf" if first and last else f"{first or last}_CV.pdf"
    else:
        filename = f"cv_app_{app_id}.pdf"

    from envoy.resume.renderer import render_pdf
    if profile and profile.linkedin_url and "linkedin_url" not in tailored_cv:
        tailored_cv["linkedin_url"] = profile.linkedin_url
    pdf_bytes = render_pdf(tailored_cv, photo_path=photo_path)

    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


# ------------------------------------------------------------------
# GET /api/applications/{id}
# ------------------------------------------------------------------

@router.get("/{app_id}")
async def get_application(app_id: int, db: DatabaseTracker = Depends(get_db)):
    conn = db._conn
    row = conn.execute(
        """
        SELECT a.id, a.job_id, a.state, a.external_id, a.applied_at,
               a.adapter, a.status, a.cover_letter,
               a.submitted_form_json, a.tailored_cv_json, a.quality_grades_json,
               a.email_status, a.last_email_at,
               j.title AS job_title, j.apply_url,
               COALESCE(c.name, j.company) AS company_name
        FROM applications a
        LEFT JOIN jobs j ON a.job_id = j.id
        LEFT JOIN companies c ON j.company_id = c.id
        WHERE a.id = ?
        """,
        (app_id,),
    ).fetchone()

    if row is None:
        raise HTTPException(status_code=404, detail="Application not found")

    submitted_answers = None
    if row["submitted_form_json"]:
        try:
            submitted_answers = json.loads(row["submitted_form_json"]).get("answers")
        except (json.JSONDecodeError, TypeError):
            pass

    tailored_cv = None
    if row["tailored_cv_json"]:
        try:
            tailored_cv = json.loads(row["tailored_cv_json"])
        except (json.JSONDecodeError, TypeError):
            pass

    quality_grades = None
    if row["quality_grades_json"]:
        try:
            quality_grades = json.loads(row["quality_grades_json"])
        except (json.JSONDecodeError, TypeError):
            pass

    return {
        "id": row["id"],
        "job_id": row["job_id"],
        "job_title": row["job_title"],
        "company_name": row["company_name"],
        "apply_url": row["apply_url"],
        "state": row["state"] or "pending",
        "adapter": row["adapter"],
        "external_id": row["external_id"],
        "submitted_at": row["applied_at"],
        "email_status": row["email_status"],
        "last_email_at": row["last_email_at"],
        "cover_letter": row["cover_letter"],
        "submitted_answers": submitted_answers,
        "tailored_cv": tailored_cv,
        "quality_grades": quality_grades,
    }


# ------------------------------------------------------------------
# POST /api/applications/{id}/suggest
# ------------------------------------------------------------------

class SuggestBody(BaseModel):
    blocked_question_id: int


@router.post("/{app_id}/suggest")
async def suggest_answer(
    app_id: int,
    body: SuggestBody,
    db: DatabaseTracker = Depends(get_db),
):
    """Generate an LLM suggestion for a blocked question on demand."""
    import asyncio

    conn = db._conn

    bq = conn.execute(
        "SELECT * FROM blocked_questions WHERE id = ? AND application_id = ?",
        (body.blocked_question_id, app_id),
    ).fetchone()
    if bq is None:
        raise HTTPException(status_code=404, detail="Blocked question not found")

    job_row = conn.execute(
        "SELECT j.* FROM applications a JOIN jobs j ON a.job_id = j.id WHERE a.id = ?",
        (app_id,),
    ).fetchone()
    if job_row is None:
        raise HTTPException(status_code=404, detail="Job not found for application")

    from envoy.candidate.profile import load_profile
    from envoy.ats.schemas import FormQuestion, QuestionOption

    profile = load_profile(db)
    if profile is None:
        raise HTTPException(status_code=400, detail="No candidate profile configured")

    options: list[QuestionOption] = []
    if bq["options_json"]:
        try:
            raw_opts = json.loads(bq["options_json"])
            for opt in raw_opts:
                if isinstance(opt, str):
                    options.append(QuestionOption(label=opt, value=opt))
                else:
                    options.append(QuestionOption(label=opt["label"], value=opt["value"]))
        except (json.JSONDecodeError, TypeError, KeyError):
            pass

    label = bq["question_label"]
    if options:
        option_list = ", ".join(o.label for o in options)
        label = f"{label} (options: {option_list})"

    question = FormQuestion(
        name="answer",
        label=label,
        field_type=bq["field_type"],
        required=bool(bq["required"]),
        options=options,
    )

    job_dict = dict(job_row)

    def _run():
        from envoy.llm.client import build_llm_client
        from envoy.llm.answer import generate_answer
        with build_llm_client() as llm:
            return generate_answer(question, job_dict, profile, llm)

    try:
        suggestion = await asyncio.get_event_loop().run_in_executor(None, _run)
    except Exception as exc:
        raise HTTPException(status_code=502, detail=f"LLM generation failed: {exc}")

    # Persist the suggestion back to the DB on main thread
    conn.execute(
        "UPDATE blocked_questions SET suggested_answer = ? WHERE id = ?",
        (suggestion, body.blocked_question_id),
    )
    conn.commit()

    return {"suggested_answer": suggestion}


def _normalize(raw: str, field_type: str) -> str:
    """Attempt LLM normalization; fall back to raw on any failure."""
    try:
        from envoy.llm.client import build_llm_client
        from envoy.llm.answer import normalize_answer
        from envoy.ats.schemas import FormQuestion

        fq = FormQuestion(
            name="answer",
            label="answer",
            field_type=field_type,
            required=True,
        )
        with build_llm_client() as llm:
            return normalize_answer(raw, fq, llm)
    except Exception:
        return raw
