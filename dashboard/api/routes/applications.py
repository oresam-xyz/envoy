"""
GET  /api/applications
GET  /api/applications/blocked
POST /api/applications/{id}/resolve
POST /api/applications/{id}/approve
POST /api/applications/{id}/reject
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel

from envoy.database.tracker import DatabaseTracker
from ..deps import get_db

router = APIRouter()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fingerprint(label: str) -> str:
    return hashlib.sha256(label.lower().strip().encode()).hexdigest()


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
               bq.status AS bq_status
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
            }
        )

    # Pending approval (Phase 4g — manual mode)
    approval_rows = conn.execute(
        """
        SELECT a.id, a.job_id,
               j.title AS job_title,
               j.apply_url,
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
            "apply_url": r["apply_url"],
        }
        for r in approval_rows
    ]

    # Unknown ATS — no adapter matched apply_url
    unknown_ats_rows = conn.execute(
        """
        SELECT a.id, a.job_id,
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

    unknown_ats = [
        {
            "id": r["id"],
            "job_id": r["job_id"],
            "job_title": r["job_title"],
            "company_name": r["company_name"],
            "apply_url": r["apply_url"],
            "score": r["score"],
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
    propagated = 0

    # Pre-read LLM settings for _normalize calls
    cfg = db.get_settings()
    llm_base_url = cfg.get("llm.base_url", "http://localhost:11434")
    llm_model = cfg.get("llm.model", "qwen2.5:7b")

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
            normalized = _normalize(item.answer, bq["field_type"], llm_base_url, llm_model)
            conn.execute(
                """
                UPDATE blocked_questions
                SET resolved_answer = ?, resolved_at = ?, status = 'resolved'
                WHERE id = ?
                """,
                (normalized, now, item.blocked_question_id),
            )
            fingerprint = _fingerprint(bq["question_label"])
            db.save_learned_answer(
                fingerprint=fingerprint,
                label=bq["question_label"],
                field_type=bq["field_type"],
                answer_value=normalized,
                answer_raw=item.answer,
                source="user_input",
            )
            propagated += _propagate_answer(
                conn, db, fingerprint, bq["question_label"], normalized, bq["field_type"], app_id, now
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
        "propagated_to": propagated,
    }


# ------------------------------------------------------------------
# POST /api/applications/{id}/approve
# POST /api/applications/{id}/reject
# ------------------------------------------------------------------

class RejectBody(BaseModel):
    notes: str | None = None


@router.post("/{app_id}/approve")
async def approve_application(app_id: int, db: DatabaseTracker = Depends(get_db)):
    """Mark a prepped application as manually applied (awaiting_approval → submitted)."""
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
    # Record the manual application timestamp
    conn.execute(
        "UPDATE applications SET applied_at = ?, status = 'applied' WHERE id = ?",
        (_now(), app_id),
    )
    conn.commit()
    db.update_application_state(app_id, "submitted")
    return {"state": "submitted"}


@router.post("/{app_id}/reject")
async def reject_application(
    app_id: int,
    body: RejectBody,
    db: DatabaseTracker = Depends(get_db),
):
    """Reject a manual-mode application."""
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
    db.update_application_state(app_id, "rejected")
    if body.notes:
        conn.execute(
            "UPDATE applications SET status = 'rejected' WHERE id = ?", (app_id,)
        )
        conn.commit()
    return {"state": "rejected"}


def _propagate_answer(
    conn,
    db: DatabaseTracker,
    fingerprint: str,
    question_label: str,
    answer_value: str,
    field_type: str,
    skip_app_id: int,
    now: str,
) -> int:
    """Auto-resolve identical blocked questions across other needs_input applications.

    Returns the number of other applications that had at least one question resolved.
    """
    import logging
    logger = logging.getLogger(__name__)

    rows = conn.execute(
        """
        SELECT bq.id, bq.application_id, bq.question_label
        FROM blocked_questions bq
        JOIN applications a ON bq.application_id = a.id
        WHERE bq.status = 'pending'
          AND bq.application_id != ?
          AND COALESCE(a.state, 'pending') = 'needs_input'
        """,
        (skip_app_id,),
    ).fetchall()

    resolved_apps: set[int] = set()
    for row in rows:
        if _fingerprint(row["question_label"]) != fingerprint:
            continue
        conn.execute(
            """
            UPDATE blocked_questions
            SET resolved_answer = ?, resolved_at = ?, status = 'resolved'
            WHERE id = ?
            """,
            (answer_value, now, row["id"]),
        )
        resolved_apps.add(row["application_id"])

    for app_id in resolved_apps:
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
                logger.debug("Application %d already past needs_input", app_id)

    return len(resolved_apps)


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
               a.submitted_form_json, a.tailored_cv_json,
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

    # Read DB state on main thread before dispatching LLM to executor
    cfg = db.get_settings()
    base_url = cfg.get("llm.base_url", "http://localhost:11434")
    model = cfg.get("llm.model", "qwen2.5:7b")
    job_dict = dict(job_row)

    def _run():
        from envoy.llm.client import LLMClient
        from envoy.llm.answer import generate_answer
        with LLMClient(base_url, model) as llm:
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


def _normalize(
    raw: str,
    field_type: str,
    base_url: str = "http://localhost:11434",
    model: str = "qwen2.5:7b",
) -> str:
    """Attempt LLM normalization; fall back to raw on any failure."""
    try:
        from envoy.llm.client import LLMClient
        from envoy.llm.answer import normalize_answer
        from envoy.ats.schemas import FormQuestion

        fq = FormQuestion(
            name="answer",
            label="answer",
            field_type=field_type,
            required=True,
        )
        with LLMClient(base_url, model) as llm:
            return normalize_answer(raw, fq, llm)
    except Exception:
        return raw
