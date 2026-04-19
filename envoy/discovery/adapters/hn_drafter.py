"""
HN outreach drafter — post-discovery step for HN Who's Hiring jobs.

For each HN-source company that has a recruiter_email but no outreach_log entry,
generates a short cold outreach email with a tailored CV attached and queues it
for review.

Entry point: run_hn_outreach_drafts(db, llm, profile)

The draft lands in the review queue as type="outreach_draft" with payload
{to, subject, body, resume_path}. Approving it sends the email via GmailClient
(handled by dashboard/api/routes/review.py _send_email).
"""

from __future__ import annotations

import json
import logging
import re
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.candidate.profile import CandidateProfile
    from envoy.database.tracker import DatabaseTracker
    from envoy.email.gmail_client import GmailClient
    from envoy.llm.client import LLMClient

logger = logging.getLogger("envoy.discovery.adapters.hn_drafter")

_TAILORED_DIR = Path.home() / ".envoy" / "resumes" / "tailored"


def run_hn_outreach_drafts(
    db: "DatabaseTracker",
    llm: "LLMClient",
    profile: "CandidateProfile",
    *,
    gmail_client: "GmailClient | None" = None,
    auto_submit: bool = False,
    structured_resume: dict | None = None,
) -> None:
    """Draft cold outreach emails for HN companies that have a contact but no draft yet."""
    if auto_submit and gmail_client is not None:
        _sweep_pending_drafts(db, gmail_client)

    companies = _get_companies_needing_draft(db)

    logger.info(
        "HN outreach drafter: %d companies to draft",
        len(companies),
        extra={"phase": "outreach", "action": "draft_start"},
    )

    for company_row in companies:
        company_id = company_row["id"]
        company_name = company_row["name"]
        recruiter_email = company_row["recruiter_email"]
        recruiter_name = company_row["recruiter_name"]

        job_raw = db.get_hn_job_raw(company_id)
        post_text = job_raw.get("text") or ""
        domain = company_row["domain"] or ""

        # contact_lookup enrichment stores confidence/source in companies.raw_json,
        # not in the job's raw_json — read from there first, fall back to job_raw.
        company_raw = json.loads(company_row["raw_json"] or "{}") if company_row["raw_json"] else {}
        lookup_meta = company_raw.get("contact_lookup") or {}
        contact_source = lookup_meta.get("source") or job_raw.get("contact_source") or "lookup"
        contact_confidence = float(
            lookup_meta.get("confidence") or job_raw.get("contact_confidence") or 0.0
        )

        # If recruiter_name is unknown, try to infer a first name from the email address
        # (e.g. nick@chestnutfi.com → "Nick", jason.dupree@baseten.co → "Jason").
        if not recruiter_name and recruiter_email:
            local = recruiter_email.split("@")[0]
            candidate_name_part = local.split(".")[0].split("_")[0]
            _NON_NAMES = {
                "hello", "hi", "info", "contact", "career", "careers", "hiring", "jobs",
                "work", "team", "talent", "support", "hr", "admin", "apply", "opportunities",
                "joinus", "agency", "mail", "noreply", "no-reply", "hello", "hey", "hey",
                "founder", "founders", "cto", "ceo", "recruiting", "recruiter", "people",
                "staffing", "enquiry", "enquiries", "general", "office",
            }
            if (
                candidate_name_part.isalpha()
                and 3 <= len(candidate_name_part) <= 10
                and candidate_name_part.lower() not in _NON_NAMES
            ):
                recruiter_name = candidate_name_part.capitalize()

        job_id = company_row["job_id"]

        # Create application early so app_id is available for CV alias stamping.
        # create_application is idempotent — returns existing active app if present.
        app_id = db.create_application(job_id)
        db._conn.execute("UPDATE applications SET adapter = 'outreach' WHERE id = ?", (app_id,))
        db._conn.commit()

        # Tailor CV to this specific job if structured resume is available
        resume_path = profile.resume_path or ""
        tailored_pdf_path: str | None = None
        if structured_resume and job_id:
            tailored_pdf_path = _tailor_cv_for_job(
                db=db,
                llm=llm,
                structured_resume=structured_resume,
                job_id=job_id,
                profile=profile,
                company_name=company_name,
                app_id=app_id,
            )
        if tailored_pdf_path:
            resume_path = tailored_pdf_path

        has_cv = bool(resume_path and Path(resume_path).is_file())

        try:
            subject, body = _draft_email(
                llm=llm,
                profile=profile,
                company_name=company_name,
                recruiter_name=recruiter_name,
                domain=domain,
                post_text=post_text,
                cv_attached=has_cv,
            )
        except Exception as exc:
            logger.warning(
                "Draft generation failed for %r: %s",
                company_name, exc,
                extra={"phase": "outreach", "action": "draft_error"},
            )
            continue

        if not subject or not body:
            logger.warning(
                "Blank subject or body for %r — skipping",
                company_name,
                extra={"phase": "outreach", "action": "draft_blank"},
            )
            continue

        if recruiter_email.lower() == profile.email.lower():
            logger.warning(
                "Skipping HN outreach — contact email matches candidate inbox (%s)",
                recruiter_email,
                extra={"phase": "outreach", "action": "self_email_skip"},
            )
            continue

        parts = profile.email.split("@", 1)
        from_address = f"{parts[0]}+app{app_id}@{parts[1]}" if len(parts) == 2 else profile.email

        # Create outreach_log row
        outreach_id = db.create_outreach(
            source="hn_who_is_hiring",
            company_name=company_name,
            contact_email=recruiter_email,
            contact_name=recruiter_name,
            contact_source=contact_source,
            contact_confidence=contact_confidence,
            subject=subject,
            body=body,
            raw_json=json.dumps({
                "company_id": company_id,
                "app_id": app_id,
                "hn_post": post_text[:500],
                "resume_path": resume_path or None,
            }),
        )

        # Queue for review
        review_id = db.create_review_item(
            "outreach_draft",
            {"to": recruiter_email, "subject": subject, "body": body,
             "from_address": from_address, "app_id": app_id,
             "resume_path": resume_path or None},
            entity_id=outreach_id,
            entity_table="outreach_log",
            reason=f"HN outreach draft for {company_name}",
            confidence=1.0,
        )

        # Link review item back to outreach_log
        db.update_outreach_status(outreach_id, "draft", review_queue_id=review_id)

        if auto_submit and gmail_client is not None:
            try:
                _, thread_id = gmail_client.send_message(
                    to=recruiter_email,
                    subject=subject,
                    body=body,
                    from_address=from_address,
                    resume_path=resume_path or None,
                )
                db.update_outreach_status(
                    outreach_id, "sent",
                    sent_at=datetime.now(timezone.utc).isoformat(),
                    gmail_thread_id=thread_id or None,
                )
                try:
                    db.update_application_state(app_id, "submitted")
                except Exception:
                    pass
                db.resolve_review_item(review_id, "approved")
                logger.info(
                    "Auto-sent outreach email to %r → %s",
                    company_name, recruiter_email,
                    extra={"phase": "outreach", "action": "auto_sent"},
                )
            except Exception as exc:
                logger.warning(
                    "Auto-send failed for outreach to %r: %s",
                    company_name, exc,
                    extra={"phase": "outreach", "action": "auto_send_error"},
                )
        else:
            logger.info(
                "Queued outreach draft for %r → %s (review #%d)",
                company_name, recruiter_email, review_id,
                extra={"phase": "outreach", "action": "draft_queued"},
            )


def _sweep_pending_drafts(db: "DatabaseTracker", gmail_client: "GmailClient") -> None:
    """Auto-send any outreach_log entries that are stuck in 'draft' status.

    Handles the case where drafts were created before auto_submit was enabled.
    Reads the payload from the linked review_queue item and sends the email.
    """
    rows = db._conn.execute(
        """
        SELECT o.id AS outreach_id, o.review_queue_id, o.raw_json AS outreach_raw,
               rq.payload_edited, rq.payload_original
        FROM outreach_log o
        JOIN review_queue rq ON rq.id = o.review_queue_id
        WHERE o.status = 'draft'
          AND rq.status = 'pending'
          AND o.source = 'hn_who_is_hiring'
        """
    ).fetchall()

    if not rows:
        return

    logger.info(
        "HN outreach sweep: %d pending draft(s) to auto-send",
        len(rows),
        extra={"phase": "outreach", "action": "sweep_start"},
    )

    for row in rows:
        outreach_id = row["outreach_id"]
        review_id = row["review_queue_id"]
        payload_str = row["payload_edited"] or row["payload_original"] or "{}"
        try:
            payload = json.loads(payload_str)
        except Exception:
            continue

        to = payload.get("to") or payload.get("contact_email")
        subject = payload.get("subject")
        body = payload.get("body")
        from_address = payload.get("from_address")
        resume_path = payload.get("resume_path")
        app_id = payload.get("app_id")

        if not all([to, subject, body]):
            logger.warning(
                "Sweep: skipping outreach_id=%d — incomplete payload", outreach_id,
                extra={"phase": "outreach", "action": "sweep_skip"},
            )
            continue

        try:
            gmail_client.send_message(
                to=to,
                subject=subject,
                body=body,
                from_address=from_address or None,
                resume_path=resume_path or None,
            )
            db.update_outreach_status(
                outreach_id, "sent",
                sent_at=datetime.now(timezone.utc).isoformat(),
            )
            if app_id:
                try:
                    db.update_application_state(app_id, "submitted")
                except Exception:
                    pass
            db.resolve_review_item(review_id, "approved")
            logger.info(
                "Sweep: auto-sent outreach_id=%d to %s",
                outreach_id, to,
                extra={"phase": "outreach", "action": "sweep_sent"},
            )
        except Exception as exc:
            logger.warning(
                "Sweep: auto-send failed for outreach_id=%d: %s",
                outreach_id, exc,
                extra={"phase": "outreach", "action": "sweep_error"},
            )


def _get_companies_needing_draft(db: "DatabaseTracker"):
    """Companies with a recruiter_email from HN but no outreach_log entry yet."""
    return db._conn.execute("""
        SELECT c.*, MIN(j.id) AS job_id
        FROM companies c
        JOIN jobs j ON j.company_id = c.id
        WHERE j.source = 'hn_who_is_hiring'
          AND c.recruiter_email IS NOT NULL
          AND c.recruiter_email != ''
          AND NOT EXISTS (
              SELECT 1 FROM outreach_log o
              WHERE o.source = 'hn_who_is_hiring'
                AND (
                  o.company_name = c.name
                  OR (c.recruiter_email IS NOT NULL AND LOWER(o.contact_email) = LOWER(c.recruiter_email))
                )
          )
        GROUP BY c.id
    """).fetchall()


def _slug(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:40]


def _tailor_cv_for_job(
    *,
    db: "DatabaseTracker",
    llm: "LLMClient",
    structured_resume: dict,
    job_id: int,
    profile: "CandidateProfile",
    company_name: str,
    app_id: int,
) -> str | None:
    """Tailor the structured resume to the job and render a PDF. Returns path or None on failure."""
    try:
        from envoy.resume.tailor import select_projects, tailor
        from envoy.resume.renderer import render_pdf

        job_row = db.get_job(job_id)
        if job_row is None:
            return None
        job = dict(job_row)

        portfolio_items = [dict(r) for r in db.get_portfolio_items() or []]
        selected_projects = select_projects(portfolio_items, job, llm)

        tailored = tailor(structured_resume, job, None, selected_projects, llm)

        # Stamp per-application email alias so replies link back to this application
        if profile.email and "@" in profile.email:
            user, domain_part = profile.email.split("@", 1)
            tailored["email"] = f"{user}+app{app_id}@{domain_part}"

        pdf_bytes = render_pdf(tailored)

        _TAILORED_DIR.mkdir(parents=True, exist_ok=True)
        out_path = _TAILORED_DIR / f"hn_{_slug(company_name)}.pdf"
        out_path.write_bytes(pdf_bytes)

        logger.info(
            "Tailored CV written to %s for %r",
            out_path, company_name,
            extra={"phase": "outreach", "action": "cv_tailored"},
        )
        return str(out_path)
    except Exception as exc:
        logger.warning(
            "CV tailoring failed for %r — falling back to base CV: %s",
            company_name, exc,
            extra={"phase": "outreach", "action": "cv_tailor_error"},
        )
        return None


def _draft_email(
    llm: "LLMClient",
    profile: "CandidateProfile",
    company_name: str,
    recruiter_name: str | None,
    domain: str,
    post_text: str,
    cv_attached: bool = False,
) -> tuple[str, str]:
    """Generate (subject, body) for a cold outreach email to an HN founder."""

    first_name = profile.preferred_name or profile.first_name or "Sam"
    candidate_name = f"{profile.first_name} {profile.last_name}".strip()
    role_desc = profile.role_description or ""
    years_exp = profile.years_of_experience or ""

    greeting = f"Hi {recruiter_name.split()[0]}," if recruiter_name else "Hi,"

    post_excerpt = post_text[:600].strip()
    closing = (
        "CV is attached — end with a simple ask: happy to jump on a quick call if there's a fit"
        if cv_attached else
        "End with a simple ask: happy to share CV or jump on a quick call"
    )

    if post_excerpt:
        post_context = (
            f"The founder posted on Hacker News 'Who is Hiring?' — here is their post:\n"
            f"---\n{post_excerpt}\n---\n\n"
            f"EMAIL REQUIREMENTS:\n"
            f"- Start with: {greeting}\n"
            f"- 3–4 sentences max. No fluff.\n"
            f"- Reference one specific thing from their HN post (role, stack, or problem they're solving)\n"
            f"- One concrete sentence about what the candidate brings\n"
            f"- {closing}\n"
            f"- Sign off: {first_name}\n"
        )
    else:
        post_context = (
            f"The founder posted on Hacker News 'Who is Hiring?' but no post body was captured.\n\n"
            f"EMAIL REQUIREMENTS:\n"
            f"- Start with: {greeting}\n"
            f"- 3–4 sentences max. No fluff.\n"
            f"- Mention you saw them on HN Who is Hiring and are reaching out directly\n"
            f"- Do NOT reference or apologise for missing post details — write as if you saw the listing\n"
            f"- One concrete sentence about what the candidate brings\n"
            f"- {closing}\n"
            f"- Sign off: {first_name}\n"
        )

    prompt = (
        f"Write a short cold outreach email from a job seeker to a founder at {company_name}.\n\n"
        f"{post_context}\n"
        f"CANDIDATE:\n"
        f"Name: {candidate_name}\n"
        f"Background: {role_desc}\n"
        f"Experience: {years_exp} years\n\n"
        f"HARD RULES:\n"
        f"- Do NOT use: 'I am writing to', 'passionate', 'excited', 'synergy', 'leverage'\n"
        f"- Sound like a human, not a template\n"
        f"- No subject line in the body — output body only\n\n"
        f"Then on a new line output exactly:\n"
        f"SUBJECT: <one line subject>\n\n"
        f"Output format:\n"
        f"<email body>\n"
        f"SUBJECT: <subject line>"
    )

    system = (
        "You are writing a brief, genuine cold outreach email on behalf of a job seeker. "
        "Output only the email body followed by SUBJECT: on the last line. No preamble."
    )

    raw = llm.complete(prompt, system=system).strip()

    # Split body and subject
    if "SUBJECT:" in raw:
        parts = raw.rsplit("SUBJECT:", 1)
        body = parts[0].strip()
        subject = parts[1].strip()
    else:
        body = raw
        subject = f"Saw your post on HN — {company_name}"

    if not body:
        raise RuntimeError("LLM returned empty email body")
    if not subject:
        subject = f"Saw your post on HN — {company_name}"

    return subject, body
