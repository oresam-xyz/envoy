"""
ApplicationRunner — Phase 4 core.

Drives a single job from state 'pending' through to 'awaiting_approval'.
Applications are always prepped (form fetched, answers resolved, CV tailored,
cover letter generated) then held in 'awaiting_approval' for the candidate
to apply manually via the review queue dashboard.

Caller responsibilities:
    1. Create an application row with state='pending' via db.create_application(job_id)
    2. Call runner.run(job_id) — the runner looks up the most-recent pending application
       for that job_id and drives it forward.

State machine (forward-only):
    pending → form_fetched → ready_to_submit → awaiting_approval
                           ↘ needs_input
    needs_input → ready_to_submit  (when user resolves blocked questions externally)

One application failing never crashes others — exceptions are caught, logged,
and returned as the string "failed".
"""

from __future__ import annotations

import json
import logging
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING

from envoy.ats.base import ATSBlockedError, ATSMaintenanceError, ATSSessionExpiredError
from envoy.ats.resolver import AnswerResolver
from envoy.ats.schemas import FilledForm

if TYPE_CHECKING:
    from envoy.ats.base import ATSAdapter
    from envoy.candidate.profile import CandidateProfile
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.application.runner")

_BOARD_URLS: dict[str, str] = {
    "careerjunction":  "https://www.careerjunction.co.za",
    "emerge":          "https://e-merge.co.za",
    "smartrecruiters": "https://jobs.smartrecruiters.com",
    "pnet":            "https://www.pnet.co.za",
    "wellfound":       "https://wellfound.com",
    "workday":         "https://myworkdayjobs.com",
    "lever":           "https://jobs.lever.co",
}

# Sources that are always pure-agency (recruiter posts on behalf of an unnamed client).
# The company field for these jobs is the agency name, not the end employer.
_PURE_AGENCY_SOURCES: frozenset[str] = frozenset({"emerge", "hire_resolve", "executive_placements"})

# Keywords that identify an agency/recruiter when they appear in a company name on
# mixed job-board sources (pnet, careerjunction, etc.).
_AGENCY_NAME_KEYWORDS: tuple[str, ...] = (
    "resourcing", "recruitment", "recruiter", "staffing", "placements",
    "consulting", "outsourcing", "talent", "hr solutions", "personnel",
    "manpower", "headhunting", "search & selection",
)


def _is_agency_company(source: str, company: str) -> bool:
    """Return True when *company* is a recruiting agency rather than the direct employer."""
    if source in _PURE_AGENCY_SOURCES:
        return True
    if company:
        low = company.lower()
        return any(kw in low for kw in _AGENCY_NAME_KEYWORDS)
    return False


class ApplicationRunner:
    """Orchestrates a single application end-to-end."""

    # Backoff minutes for each failure attempt (1-indexed: index 0 = after 1st failure).
    # Attempt 5 transitions to terminal submit_failed instead of scheduling a retry.
    _BACKOFF_MINUTES: tuple[int, ...] = (15, 60, 240, 1440)

    def __init__(
        self,
        db: "DatabaseTracker",
        candidate: "CandidateProfile",
        adapters: list["ATSAdapter"],
        llm_client=None,
        notifier=None,
        config=None,
        grader_llm_client=None,
    ) -> None:
        self._db = db
        self._candidate = candidate
        self._adapters = adapters
        self._llm = llm_client
        self._grader_llm = grader_llm_client  # local Ollama for grading; falls back to _llm if None
        self._notifier = notifier
        self._config = config  # LimitsConfig (or any object with auto_submit_enabled attr)

    def run(self, job_id: int) -> str:
        """Drive a job from 'pending' to 'submitted' or 'needs_input'.

        Returns the final state string, or 'failed' on unexpected error.
        """
        try:
            return self._run_inner(job_id)
        except ATSMaintenanceError as exc:
            # Platform is temporarily down — leave application in pending so the
            # next orchestrator cycle retries automatically. No review item, no
            # notification: there is nothing a human can do right now.
            logger.warning(
                "ATS maintenance — skipping job_id=%s (will retry next cycle): %s",
                job_id,
                exc,
                extra={"phase": "runner", "job_id": job_id},
            )
            return "skipped"
        except ATSSessionExpiredError as exc:
            self._handle_session_expired(job_id, exc)
            return "failed"
        except ATSBlockedError as exc:
            self._handle_ats_blocked(job_id, exc)
            return "failed"
        except Exception:
            logger.exception("ApplicationRunner failed for job_id=%s", job_id)
            return "failed"

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _run_inner(self, job_id: int) -> str:
        # 1. Load job
        job_row = self._db.get_job(job_id)
        if job_row is None:
            raise ValueError(f"Job {job_id} not found")
        job = dict(job_row)

        # 2. Look up the most-recent pending application for this job
        app_id = self._get_pending_application_id(job_id)
        if app_id is None:
            raise ValueError(f"No pending application found for job_id={job_id}")

        # 3. Resolve ATS adapter
        apply_url = job.get("apply_url") or ""
        adapter = self._find_adapter(apply_url)
        if adapter is None:
            self._db.update_application_state(app_id, "unknown_ats")
            if self._notifier is not None:
                self._notifier.notify(
                    "unknown_ats",
                    apply_url,
                    job.get("title") or "",
                    job.get("company") or "",
                )
            logger.info(
                "No ATS adapter for apply_url=%r — marked unknown_ats",
                apply_url,
                extra={"phase": "runner", "job_id": job_id},
            )
            return "unknown_ats"

        # 3.5 — Refresh competition signals for freelance platforms before expensive work.
        # Freelancer/Truelancer projects can accumulate hundreds of bids between discovery
        # and application time. Re-fetch the live bid count, persist it, and skip if the
        # project is now saturated or dead.
        source = job.get("source", "")
        if source in {"freelancer", "truelancer"}:
            fresh_raw = self._fetch_fresh_competition(job)
            if fresh_raw is not None:
                existing_raw: dict = json.loads(job.get("raw_json") or "{}") or {}
                existing_raw.update(fresh_raw)
                raw_str = json.dumps(existing_raw)
                self._db._conn.execute(
                    "UPDATE jobs SET raw_json = ? WHERE id = ?", (raw_str, job_id)
                )
                self._db._conn.commit()
                job["raw_json"] = raw_str

                bid_count = int(fresh_raw.get("bid_count") or 0)
                age_h = float(existing_raw.get("project_age_hours") or 0)
                pf_only = bool(existing_raw.get("upgrades_pf_only"))
                qualified = bool(existing_raw.get("upgrades_qualified"))
                proj_status = existing_raw.get("project_status", "open")
                saturated = (
                    (source == "freelancer" and (
                        proj_status != "open"
                        or pf_only
                        or qualified
                        or bid_count >= 80
                        or (bid_count >= 40 and age_h >= 72)
                    ))
                    or (source == "truelancer" and bid_count >= 20 and age_h >= 168)
                )
                if saturated:
                    if source == "freelancer":
                        if proj_status != "open":
                            skip_reason = f"project closed (status={proj_status!r})"
                        elif pf_only:
                            skip_reason = "Preferred Freelancers only"
                        elif qualified:
                            skip_reason = "skill test required (qualified)"
                        else:
                            skip_reason = f"{bid_count} bids (age {age_h:.0f}h) — competition too high"
                    else:
                        skip_reason = f"{bid_count} bids (age {age_h:.0f}h) — competition too high"
                    logger.info(
                        "Pre-apply competition check: skipping job_id=%s source=%s — %s",
                        job_id, source, skip_reason,
                    )
                    self._db.update_application_state(app_id, "rejected")
                    self._db.update_application_status(
                        app_id, "rejected",
                        notes=f"Skipped at apply time: {skip_reason}",
                    )
                    return "skipped"

        # 4. Fetch form → form_fetched
        logger.info("Fetching form for job_id=%s via %s", job_id, type(adapter).__name__)
        form_spec = adapter.get_form(job)
        # Guard: if resuming from a stalled form_fetched app the state is already
        # correct — trying to transition form_fetched → form_fetched raises ValueError.
        _app_now = self._db.get_application(app_id)
        if not _app_now or _app_now["state"] != "form_fetched":
            self._db.update_application_state(app_id, "form_fetched")

        # 5. Resolve answers
        resolver = AnswerResolver(self._db, self._candidate, self._llm)
        answers, blocked_with_reasons, disqualifiers = resolver.resolve_form(form_spec, job, app_id=app_id)

        # 5a. Disqualifying question found — abort and mark the job disqualified
        if disqualifiers:
            dq_label = disqualifiers[0].label[:80]
            reason = f"office_required: {dq_label}"
            self._db.update_job_score(
                job_id,
                job.get("score") or 0.0,
                json.loads(job.get("score_breakdown") or "{}"),
                "disqualified",
                reason,
            )
            self._db.update_application_state(app_id, "rejected")
            logger.info(
                "Job %s disqualified at form-fill time — %s", job_id, reason,
            )
            return "disqualified"

        # 6. Blocked questions → needs_input
        if blocked_with_reasons:
            blocked_dicts = []
            for q, reason in blocked_with_reasons:
                suggestion = None
                if self._llm:
                    try:
                        from envoy.llm.answer import generate_answer
                        # For select fields, append options to the label so the LLM
                        # can pick a valid value rather than inventing free text.
                        hint_q = q
                        if q.options:
                            from dataclasses import replace
                            option_list = ", ".join(o.label for o in q.options)
                            hint_q = replace(q, label=f"{q.label} (options: {option_list})")
                        suggestion = generate_answer(hint_q, job, self._candidate, self._llm)
                    except Exception:
                        logger.debug(
                            "Suggestion generation failed for %r", q.label, exc_info=True
                        )
                blocked_dicts.append(
                    {
                        "question_label":  q.label,
                        "field_type":      q.field_type,
                        "required":        q.required,
                        "options_json":    (
                            json.dumps([{"label": o.label, "value": o.value} for o in q.options])
                            if q.options else None
                        ),
                        "suggested_answer": suggestion,
                        "reasoning":        reason,
                    }
                )
            self._db.save_blocked_questions(app_id, job_id, blocked_dicts)
            self._db.update_application_state(app_id, "needs_input")
            logger.info(
                "Application %s needs_input — %d blocked question(s)", app_id, len(blocked_with_reasons)
            )
            from envoy.events import emit
            emit("application_event", {
                "job_id": job_id,
                "title": job.get("title") or "",
                "company": job.get("company") or "",
                "state": "needs_input",
                "blocked": len(blocked_with_reasons),
            })
            return "needs_input"

        # 7. Tailor resume (best-effort — falls back to original on any failure)
        tailored_resume_path = self._candidate.resume_path or ""
        _temp_pdf_path: Path | None = None
        _selected_projects: list[dict] = []
        _tailored_cv: dict | None = None
        _quality_log: dict = {}  # collects grader results from tailor + cover letter
        try:
            if self._llm and self._candidate.resume_path:
                structured = self._db.load_resume_structured()
                if structured:
                    from envoy.resume.tailor import select_projects, tailor
                    from envoy.resume.renderer import render_pdf
                    items = [dict(r) for r in self._db.get_portfolio_items()]
                    _selected_projects = select_projects(items, job, self._llm)
                    # Augment structured with profile skills so the hallucination
                    # checker can verify skill claims against the full skills list,
                    # not just the experience bullets extracted from the PDF.
                    extras: dict = {}
                    if self._candidate.skills and "skills" not in structured:
                        extras["skills"] = self._candidate.skills
                    if self._candidate.linkedin_url and "linkedin_url" not in structured:
                        extras["linkedin_url"] = self._candidate.linkedin_url
                    if extras:
                        structured = {**structured, **extras}
                    _tailored_cv = tailor(structured, job, None, _selected_projects, self._llm, grader_llm=self._grader_llm, quality_log=_quality_log)
                    # Tag the CV email with a hashed alias so replies link back to this application
                    if self._candidate.email:
                        from envoy.email.monitor import _app_alias_tag
                        user, _, domain = self._candidate.email.partition("@")
                        _tailored_cv["email"] = f"{user}+{_app_alias_tag(app_id)}@{domain}"
                    else:
                        _tailored_cv["email"] = self._candidate.email
                    pdf_bytes = render_pdf(
                        _tailored_cv,
                        photo_path=self._candidate.photo_path,
                    )
                    tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
                    tmp.write(pdf_bytes)
                    tmp.close()
                    _temp_pdf_path = Path(tmp.name)
                    tailored_resume_path = str(_temp_pdf_path)
                    logger.info(
                        "Tailored resume written to %s for job_id=%s",
                        _temp_pdf_path,
                        job_id,
                    )
        except Exception as _tailor_exc:
            logger.warning(
                "Resume tailoring failed for job_id=%s, using original",
                job_id,
                exc_info=True,
            )

        # 8. Generate written content based on FormSpec.content_type.
        # Only generate if we have a tailored CV to ground the content; without it
        # the model has no concrete experience to draw from and will hallucinate.
        #
        # Dispatch table — keyed on FormSpec.content_type:
        #   "cover_letter" → standard job application letter (default)
        #   "proposal"     → short freelance pitch (PPH, Freelancer, Twine, Truelancer)
        #   "none"         → skip generation entirely
        #
        # TODO: if a 4th distinct content_type is needed, replace this dict dispatch
        # with a TailoringAdapter class hierarchy (one subclass per type, each owning
        # both generate() and inject() logic). See FormSpec.content_type docstring.
        cover_letter_text: str | None = None
        _content_type = form_spec.content_type  # set by the ATS adapter in get_form()

        if self._llm and _tailored_cv is not None and _content_type != "none":
            from envoy.resume.cover_letter import (
                generate_cover_letter,
                generate_freelance_proposal,
            )

            # Strip the company name when the posting is from a recruiting agency so
            # the cover letter doesn't address the recruiter as the direct employer.
            _job_for_letter = dict(job)
            if _is_agency_company(job.get("source", ""), job.get("company") or ""):
                _job_for_letter["company"] = ""

            # CONTENT_GENERATORS: content_type → (callable, log_label)
            # Add new entries here when new content types are introduced.
            _CONTENT_GENERATORS = {
                "cover_letter": (
                    lambda: generate_cover_letter(
                        _job_for_letter, None, self._candidate, _selected_projects, _tailored_cv, self._llm,
                        grader_llm=self._grader_llm,
                        quality_log=_quality_log,
                    ),
                    "Cover letter",
                ),
                "proposal": (
                    lambda: generate_freelance_proposal(
                        job, self._candidate, _selected_projects, _tailored_cv, self._llm,
                        grader_llm=self._grader_llm,
                        quality_log=_quality_log,
                    ),
                    "Freelance proposal",
                ),
            }

            entry = _CONTENT_GENERATORS.get(_content_type)
            if entry is not None:
                gen_fn, log_label = entry
                try:
                    cover_letter_text = gen_fn()
                    logger.info("%s generated for job_id=%s", log_label, job_id)
                    self._db._conn.execute(
                        "UPDATE applications SET cover_letter = ? WHERE id = ?",
                        (cover_letter_text, app_id),
                    )
                    self._db._conn.commit()
                    if _quality_log:
                        self._db.save_quality_grades(app_id, _quality_log)
                except Exception as _gen_exc:
                    logger.warning(
                        "%s generation failed for job_id=%s", log_label, job_id, exc_info=True
                    )
            else:
                logger.warning(
                    "Unknown content_type=%r for job_id=%s — skipping content generation",
                    _content_type, job_id,
                )

        # 9. Inject content into the matching form field.
        if cover_letter_text:
            if _content_type == "proposal":
                # Freelance boards: inject into the dedicated proposal_text field.
                from envoy.ats.schemas import FilledAnswer
                answers = [a for a in answers if a.name != "proposal_text"]
                answers.append(FilledAnswer(name="proposal_text", value=cover_letter_text))
                logger.info("Proposal injected into proposal_text for job_id=%s", job_id)
            else:
                # Standard: inject cover letter into any "cover letter" labelled textarea.
                cl_q = next(
                    (
                        q for q in form_spec.questions
                        if "cover letter" in q.label.lower() and q.field_type == "textarea"
                    ),
                    None,
                )
                if cl_q:
                    from envoy.ats.schemas import FilledAnswer
                    answers = [a for a in answers if a.name != cl_q.name]
                    answers.append(FilledAnswer(name=cl_q.name, value=cover_letter_text))
                    logger.info(
                        "Cover letter injected into field %r for job_id=%s", cl_q.name, job_id
                    )

        # Inject city for Greenhouse location autocomplete (#candidate-location is a
        # built-in Greenhouse field not returned by the questions API).
        _city = getattr(self._candidate, "city", None)
        if _city and not any(a.name == "candidate-location" for a in answers):
            from envoy.ats.schemas import FilledAnswer
            answers.append(FilledAnswer(name="candidate-location", value=_city))

        # 10. Build FilledForm → ready_to_submit → awaiting_approval (manual apply)
        try:
            _first = (self._candidate.first_name or "").strip()
            _last = (self._candidate.last_name or "").strip()
            _cv_filename = (
                f"{'_'.join(p for p in [_first, _last] if p)}_CV.pdf"
                if _first or _last else None
            )
            filled = FilledForm(
                form_spec=form_spec,
                answers=answers,
                resume_path=tailored_resume_path,
                cover_letter=cover_letter_text,
                app_id=app_id,
                attachment_filename=_cv_filename,
            )
            self._db.update_application_state(app_id, "ready_to_submit")
            self._db.save_application_audit(app_id, filled, _tailored_cv)
            self._db.update_application_state(app_id, "awaiting_approval")
            # Mark as agent-approved so the sweep can pick it up for auto-submit.
            self._db.set_agent_approved(app_id)
            from envoy.events import emit as _emit
            _emit("application_event", {
                "job_id": job_id,
                "title": job.get("title") or "",
                "company": job.get("company") or "",
                "state": "awaiting_approval",
            })

            # Auto-submit if the adapter supports it and the setting is on.
            # ATSBlockedError propagates to outer run() → ats_blocked handling.
            # Any other exception is caught here: application stays at awaiting_approval
            # and Discord already fired the awaiting_approval ping above.
            source = job.get("source") or ""
            _settings = self._db.get_settings()
            _per_source = _settings.get(f"discovery.sources.{source}.auto_submit")
            _global_auto = _settings.get(
                "limits.auto_submit_enabled",
                getattr(self._config, "auto_submit_enabled", False),
            )
            auto_submit_on = _per_source if _per_source is not None else _global_auto
            if adapter.can_auto_submit and auto_submit_on:
                try:
                    submit_result = adapter.submit(job, filled)
                    if submit_result.success:
                        self._db.update_application_state(
                            app_id,
                            "submitted",
                            external_id=submit_result.external_id,
                            adapter=job.get("ats_type") or "",
                        )
                        self._db.update_application_status(
                            app_id, "applied", notes=submit_result.notes
                        )
                        self._db._conn.execute(
                            "UPDATE applications SET applied_at = ? WHERE id = ?",
                            (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"), app_id),
                        )
                        self._db._conn.commit()
                        if self._notifier is not None:
                            self._notifier.notify(
                                "submitted",
                                job.get("apply_url") or "",
                                job.get("title") or "",
                                job.get("company") or "",
                            )
                        logger.info(
                            "Application %s auto-submitted (job_id=%s adapter=%s)",
                            app_id,
                            job_id,
                            type(adapter).__name__,
                        )
                        return "submitted"
                    elif submit_result.redirect_domain:
                        # Third-party ATS redirect. Only mark unknown_ats if we have
                        # no adapter for the redirect target — otherwise leave at
                        # awaiting_approval so the candidate can apply manually.
                        redirect_adapter = self._find_adapter(
                            f"https://{submit_result.redirect_domain}/"
                        )
                        self._db._conn.execute(
                            "UPDATE applications SET notes = ? WHERE id = ?",
                            (f"cj_redirect:{submit_result.redirect_domain}", app_id),
                        )
                        self._db._conn.commit()
                        if redirect_adapter is not None:
                            logger.info(
                                "Application %s → awaiting_approval (CJ redirect to %s, adapter %s exists, job_id=%s)",
                                app_id, submit_result.redirect_domain, type(redirect_adapter).__name__, job_id,
                            )
                            return "awaiting_approval"
                        self._db.update_application_state(app_id, "unknown_ats")
                        if self._notifier is not None:
                            self._notifier.notify(
                                "unknown_ats",
                                submit_result.redirect_domain,
                                job.get("title") or "",
                                job.get("company") or "",
                            )
                        logger.info(
                            "Application %s → unknown_ats (CJ third-party redirect to %s, no adapter, job_id=%s)",
                            app_id, submit_result.redirect_domain, job_id,
                        )
                        return "unknown_ats"
                    else:
                        logger.warning(
                            "Application %s auto-submit returned success=False (job_id=%s): %s",
                            app_id,
                            job_id,
                            submit_result.notes,
                        )
                except ATSBlockedError:
                    raise  # outer run() handles → ats_blocked
                except ATSMaintenanceError as exc:
                    # Platform is temporarily down — form content is already prepared so
                    # leave at awaiting_approval (visible in dashboard) rather than
                    # reverting to pending.  Candidate can retry manually when it recovers.
                    logger.warning(
                        "Application %s auto-submit skipped — platform maintenance "
                        "(job_id=%s): %s",
                        app_id,
                        job_id,
                        exc,
                    )
                except Exception:
                    logger.warning(
                        "Application %s auto-submit failed (job_id=%s) — staying at awaiting_approval",
                        app_id,
                        job_id,
                        exc_info=True,
                    )

            logger.info(
                "Application %s prepped for manual apply (job_id=%s)", app_id, job_id
            )
            return "awaiting_approval"
        finally:
            if _temp_pdf_path is not None:
                _temp_pdf_path.unlink(missing_ok=True)

    def _handle_session_expired(self, job_id: int, exc: ATSSessionExpiredError) -> None:
        """Create a deduped review queue item for a session-expiry event."""
        existing = self._db.get_pending_review_items(type="session_expired")
        for item in existing:
            p = item["payload_original"]
            payload = json.loads(p) if isinstance(p, str) else p
            if payload.get("board") == exc.board:
                logger.warning(
                    "Session expired for board=%s (review item already pending)", exc.board
                )
                return

        self._db.create_review_item(
            type="session_expired",
            payload_original={
                "board":     exc.board,
                "board_url": _BOARD_URLS.get(exc.board, ""),
                "message":   str(exc),
            },
            reason=f"Chrome session expired — {exc.board}",
        )
        if self._notifier is not None:
            self._notifier.notify("session_expired", str(exc), "", "")
        logger.warning(
            "Session expired for board=%s job_id=%s",
            exc.board,
            job_id,
            extra={"phase": "runner", "job_id": job_id},
        )

    def _handle_ats_blocked(self, job_id: int, exc: ATSBlockedError) -> None:
        """Transition to ats_blocked and create a deduped review queue item."""
        app_id = self._get_pending_application_id(job_id)
        if app_id is None:
            # Also check ats_blocked state — the app may already be in that state on retry
            row = self._db._conn.execute(
                "SELECT id, state FROM applications WHERE job_id = ? ORDER BY id DESC LIMIT 1",
                (job_id,),
            ).fetchone()
            if row:
                app_id = row["id"]

        if app_id is None:
            logger.warning(
                "ATSBlockedError for job_id=%s but no application found", job_id,
                extra={"phase": "runner", "job_id": job_id},
            )
            return

        # Get the current state so we can restore it on retry
        state_row = self._db._conn.execute(
            "SELECT state FROM applications WHERE id = ?", (app_id,)
        ).fetchone()
        current_state = (state_row["state"] or "pending") if state_row else "pending"

        # Transition application to ats_blocked (no-op if already blocked)
        if current_state != "ats_blocked":
            self._db.set_application_blocked(app_id, current_state, str(exc))

        # Deduplicate: one pending review item per application
        existing = self._db.get_pending_review_items(type="ats_blocked")
        for item in existing:
            if item["entity_id"] == app_id and item["entity_table"] == "applications":
                logger.warning(
                    "ATS blocked for app_id=%s (review item already pending)", app_id,
                    extra={"phase": "runner", "job_id": job_id},
                )
                return

        job_row = self._db.get_job(job_id)
        job = dict(job_row) if job_row else {}
        apply_url = job.get("apply_url") or ""
        ats_type = job.get("ats_type") or ""
        board_url = _BOARD_URLS.get(ats_type, apply_url)

        self._db.create_review_item(
            type="ats_blocked",
            payload_original={
                "app_id":    app_id,
                "job_id":    job_id,
                "apply_url": apply_url,
                "board":     ats_type,
                "board_url": board_url,
                "message":   str(exc),
            },
            entity_id=app_id,
            entity_table="applications",
            reason=f"ATS blocked — {ats_type or apply_url}",
        )
        if self._notifier is not None:
            self._notifier.notify("ats_blocked", apply_url, job.get("title") or "", job.get("company") or "")
        logger.warning(
            "ATS blocked for job_id=%s app_id=%s board=%s reason=%s",
            job_id, app_id, ats_type, str(exc),
            extra={"phase": "runner", "job_id": job_id},
        )

    # ------------------------------------------------------------------
    # Competition signal refresh (freelance platforms)
    # ------------------------------------------------------------------

    def _fetch_fresh_competition(self, job: dict) -> dict | None:
        """Fetch live bid/proposal count for a freelance project.

        Returns a dict with at least ``bid_count`` on success, or None if
        the API call fails (caller proceeds with stale data in that case).
        """
        source = job.get("source", "")
        external_id = job.get("external_id", "")
        try:
            if source == "freelancer":
                return self._refresh_freelancer(external_id)
            if source == "truelancer":
                return self._refresh_truelancer(external_id)
        except Exception:
            logger.warning(
                "Competition refresh failed for job_id=%s source=%s — using stale data",
                job.get("id"), source, exc_info=True,
            )
        return None

    @staticmethod
    def _refresh_freelancer(external_id: str) -> dict | None:
        """GET a single Freelancer project and return fresh competition signals.

        Returns bid_count plus upgrade flags (pf_only, qualified) and project
        status so the saturation check can skip ineligible or closed projects
        before any LLM work is done.
        """
        import httpx
        import urllib.parse as _urlparse
        from envoy.credentials.store import CredentialsStore as _CS

        project_id = external_id.removeprefix("freelancer_")
        if not project_id.isdigit():
            return None

        # Load credentials for auth (ids[] endpoint requires freelancer-auth-v2)
        try:
            _store = _CS()
            _auth_hash = _store.get("freelancer_auth_hash") or ""
            _xsrf = _store.get("freelancer_xsrf_token") or ""
            _uid = _store.get("freelancer_user_id") or ""
        except Exception:
            _auth_hash = _xsrf = _uid = ""
        _auth_v2 = f"{_uid};{_urlparse.unquote(_auth_hash)}" if _uid and _auth_hash else ""
        _cookie = (
            f"GETAFREE_AUTH_HASH_V2={_auth_hash}; XSRF-TOKEN={_xsrf}"
            + (f"; GETAFREE_USER_ID={_uid}" if _uid else "")
        )

        url = "https://www.freelancer.com/api/projects/0.1/projects/"
        params = {"projects[]": project_id, "bid_details": "true", "upgrade_details": "true",
                  "webapp": "1", "compact": "true", "new_errors": "true", "new_pools": "true"}
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json",
            "Cookie": _cookie,
            "X-XSRF-TOKEN": _xsrf,
        }
        if _auth_v2:
            headers["freelancer-auth-v2"] = _auth_v2
            headers["freelancer-app-name"] = "main"
            headers["freelancer-app-platform"] = "web"
        resp = httpx.get(url, params=params, headers=headers, timeout=12.0, follow_redirects=True)
        resp.raise_for_status()
        data = resp.json()
        result = data.get("result") or {}
        # The ids[] endpoint returns projects as a dict keyed by ID, or a list
        projects_raw = result.get("projects") or []
        if isinstance(projects_raw, dict):
            projects_raw = list(projects_raw.values())
        if not projects_raw:
            return None
        project = projects_raw[0]
        bid_stats = project.get("bid_stats") or {}
        bid_count = int(bid_stats.get("bid_count") or 0)
        upgrades = project.get("upgrades") or {}
        logger.debug("Freelancer refresh: project_id=%s bid_count=%d", project_id, bid_count)
        return {
            "bid_count": bid_count,
            "project_status": project.get("frontend_project_status") or "open",
            "upgrades_pf_only": bool(upgrades.get("pf_only")),
            "upgrades_qualified": bool(upgrades.get("qualified")),
        }

    @staticmethod
    def _refresh_truelancer(external_id: str) -> dict | None:
        """GET a single Truelancer project and return fresh bid_count."""
        import httpx

        project_id = external_id.removeprefix("truelancer_")
        if not project_id.isdigit():
            return None

        url = f"https://api.truelancer.com/api/v1/projects/{project_id}"
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json",
        }
        resp = httpx.get(url, headers=headers, timeout=12.0, follow_redirects=True)
        resp.raise_for_status()
        data = resp.json()
        job_data = data.get("job") or data
        bid_count = int(
            job_data.get("total_proposals")
            or job_data.get("bid_count")
            or job_data.get("bids_count")
            or 0
        )
        logger.debug("Truelancer refresh: project_id=%s bid_count=%d", project_id, bid_count)
        return {"bid_count": bid_count}

    # ------------------------------------------------------------------
    # Auto-submit sweep — awaiting_approval → submitted without LLM work
    # ------------------------------------------------------------------

    def _handle_submit_failure(
        self,
        app_id: int,
        job: dict,
        reason: str,
        *,
        maintenance: bool = False,
    ) -> str:
        """Increment attempt counter, apply backoff, and transition to submit_failed at cap.

        Returns 'submit_failed' when the cap (5 attempts) is reached, else 'awaiting_approval'.
        """
        current = self._db.get_submit_attempt_count(app_id)
        if maintenance:
            backoff = 30
        else:
            idx = min(current, len(self._BACKOFF_MINUTES) - 1)
            backoff = self._BACKOFF_MINUTES[idx]
        new_count = self._db.increment_submit_attempt(app_id, backoff)
        if new_count >= 5:
            self._db.update_application_state(app_id, "submit_failed")
            self._db.create_review_item(
                "submit_failed",
                {"app_id": app_id, "reason": reason, "attempts": new_count},
                entity_id=app_id,
                entity_table="applications",
                reason=f"Auto-submit failed {new_count}× ({reason})",
            )
            if self._notifier is not None:
                self._notifier.notify(
                    "submit_failed",
                    f"max retries exceeded — {reason}",
                    job.get("title") or "",
                    job.get("company") or "",
                )
            logger.warning(
                "submit_awaiting_approval: app_id=%s reached max retries (%d) → submit_failed",
                app_id, new_count,
            )
            return "submit_failed"
        logger.warning(
            "submit_awaiting_approval: app_id=%s attempt %d/%d failed (%s), next retry in %d min",
            app_id, new_count, 5, reason, backoff,
        )
        return "awaiting_approval"

    def submit_awaiting_approval(self, app_id: int, *, force: bool = False) -> str:
        """Attempt to auto-submit a single awaiting_approval application.

        All expensive content (tailored CV, cover letter, form answers) was already
        persisted at prep time — this method only re-renders the PDF and calls
        adapter.submit().  No LLM calls are made.

        Args:
            app_id: Application to submit.
            force:  When True, bypass per-source and global auto_submit settings.
                    Used by the dashboard "APPROVE & SUBMIT" button so that a
                    manually-triggered submission is never blocked by a disabled
                    per-source toggle.

        Returns 'submitted', 'awaiting_approval' (kept as-is), or 'skipped'
        (adapter ineligible / no can_auto_submit support).
        """
        app_row = self._db.get_application(app_id)
        if app_row is None or app_row["state"] != "awaiting_approval":
            return "skipped"

        job_id = app_row["job_id"]
        job_row = self._db.get_job(job_id)
        if job_row is None:
            return "skipped"
        job = dict(job_row)

        apply_url = job.get("apply_url") or ""
        adapter = self._find_adapter(apply_url)
        if adapter is None or not adapter.can_auto_submit:
            return "skipped"

        if not force:
            # Only sweep apps that Claude has explicitly prepared via prepare_application().
            if app_row["agent_approved_at"] is None:
                return "skipped"
            source = job.get("source", "")
            settings = self._db.get_settings()
            per_source_auto = settings.get(f"discovery.sources.{source}.auto_submit")
            _global_auto = settings.get(
                "limits.auto_submit_enabled",
                getattr(self._config, "auto_submit_enabled", False),
            )
            auto_submit_on = per_source_auto if per_source_auto is not None else _global_auto
            if not auto_submit_on:
                return "skipped"

        _temp_pdf_path: Path | None = None
        try:
            # Re-fetch form spec (adapters may need it for submission routing).
            try:
                form_spec = adapter.get_form(job)
            except Exception:
                logger.warning(
                    "submit_awaiting_approval: get_form failed for app_id=%s job_id=%s — skipping",
                    app_id, job_id, exc_info=True,
                )
                return "awaiting_approval"

            # Reconstruct answers from saved audit data.
            import json as _json
            from envoy.ats.schemas import FilledAnswer, FilledForm
            raw_form = _json.loads(app_row["submitted_form_json"] or "{}")
            answers = [
                FilledAnswer(
                    name=a["name"],
                    value=a["value"],
                    source=a.get("source", "audit"),
                    confidence=a.get("confidence", 1.0),
                )
                for a in raw_form.get("answers", [])
            ]

            # For proposal-type forms (Twine, PPH, Freelancer etc.), the proposal
            # text is stored in cover_letter via prepare_application() but must be
            # injected into the answers as proposal_text for the adapter to find it.
            # This recovers apps where the audit JSON was empty (e.g. proposal
            # generation failed during _run_inner but cover letter was later set
            # via prepare_application).
            cl_val = (app_row["cover_letter"] or "").strip()
            if (
                cl_val
                and form_spec.content_type == "proposal"
                and not any(a.name == "proposal_text" for a in answers)
            ):
                answers.append(FilledAnswer(name="proposal_text", value=cl_val))

            # For HireResolve, inject fields added to _STANDARD_QUESTIONS after some
            # apps were already prepared. These fields are missing from their stored
            # submitted_form_json but required by the current form.
            if job.get("ats_type") == "hire_resolve":
                if cl_val and not any(a.name == "ApplicationForm.ExperienceSummary" for a in answers):
                    answers.append(FilledAnswer(
                        name="ApplicationForm.ExperienceSummary",
                        value=cl_val,
                        source="profile",
                        confidence=1.0,
                    ))
                _nat_id = getattr(self._candidate, "national_id", None)
                if _nat_id and not any(a.name == "ApplicationForm.SaIdNumber" for a in answers):
                    answers.append(FilledAnswer(
                        name="ApplicationForm.SaIdNumber",
                        value=_nat_id,
                        source="profile",
                        confidence=1.0,
                    ))
                _eth_list = getattr(self._candidate, "ethnicity", None) or []
                if _eth_list and not any(a.name == "ApplicationForm.Ethnicity" for a in answers):
                    answers.append(FilledAnswer(
                        name="ApplicationForm.Ethnicity",
                        value=str(_eth_list[0]),
                        source="profile",
                        confidence=1.0,
                    ))
                # CountryId is not stored in form answers (added to the adapter after prep);
                # inject it so _build_form_payload's presence-check fires correctly.
                if not any(a.name == "ApplicationForm.CountryId" for a in answers):
                    answers.append(FilledAnswer(
                        name="ApplicationForm.CountryId",
                        value="1",
                        source="profile",
                        confidence=1.0,
                    ))

            # Re-render tailored PDF from saved JSON (avoids re-running LLM tailor).
            resume_path = self._candidate.resume_path or ""
            tailored_cv_raw = app_row["tailored_cv_json"]
            if tailored_cv_raw:
                try:
                    from envoy.resume.renderer import render_pdf
                    tailored_cv = _json.loads(tailored_cv_raw)
                    if self._candidate.linkedin_url and "linkedin_url" not in tailored_cv:
                        tailored_cv["linkedin_url"] = self._candidate.linkedin_url
                    pdf_bytes = render_pdf(tailored_cv, photo_path=self._candidate.photo_path)
                    tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
                    tmp.write(pdf_bytes)
                    tmp.close()
                    _temp_pdf_path = Path(tmp.name)
                    resume_path = str(_temp_pdf_path)
                except Exception:
                    logger.warning(
                        "submit_awaiting_approval: PDF re-render failed for app_id=%s — using original resume",
                        app_id, exc_info=True,
                    )

            _first = (self._candidate.first_name or "").strip()
            _last = (self._candidate.last_name or "").strip()
            _cv_filename = (
                f"{'_'.join(p for p in [_first, _last] if p)}_CV.pdf"
                if _first or _last else None
            )

            # Inject city for Greenhouse location autocomplete if not already present.
            _city = getattr(self._candidate, "city", None)
            if _city and not any(a.name == "candidate-location" for a in answers):
                from envoy.ats.schemas import FilledAnswer
                answers.append(FilledAnswer(name="candidate-location", value=_city))

            filled = FilledForm(
                form_spec=form_spec,
                answers=answers,
                resume_path=resume_path,
                cover_letter=app_row["cover_letter"],
                app_id=app_id,
                attachment_filename=_cv_filename,
            )

            try:
                submit_result = adapter.submit(job, filled)
            except ATSBlockedError:
                logger.warning(
                    "submit_awaiting_approval: ATS blocked for app_id=%s job_id=%s",
                    app_id, job_id,
                )
                return self._handle_submit_failure(app_id, job, "ats_blocked")
            except ATSMaintenanceError as exc:
                logger.warning(
                    "submit_awaiting_approval: platform maintenance for app_id=%s job_id=%s: %s",
                    app_id, job_id, exc,
                )
                if self._notifier is not None:
                    self._notifier.notify(
                        "submit_maintenance",
                        f"{job.get('ats_type') or 'unknown'} — {exc}",
                        job.get("title") or "",
                        job.get("company") or "",
                    )
                return self._handle_submit_failure(app_id, job, "maintenance", maintenance=True)
            except Exception as exc:
                logger.warning(
                    "submit_awaiting_approval: submit failed for app_id=%s job_id=%s",
                    app_id, job_id, exc_info=True,
                )
                return self._handle_submit_failure(app_id, job, type(exc).__name__)

            if submit_result.success:
                try:
                    self._db.update_application_state(
                        app_id,
                        "submitted",
                        external_id=submit_result.external_id,
                        adapter=job.get("ats_type") or "",
                    )
                except ValueError as _e:
                    # Another process (daemon or concurrent MCP call) already
                    # transitioned this app to 'submitted' — treat as success.
                    if "submitted" in str(_e):
                        logger.info(
                            "submit_awaiting_approval: app_id=%s already submitted by "
                            "concurrent process — treating as success",
                            app_id,
                        )
                        return "submitted"
                    raise
                self._db.update_application_status(app_id, "applied", notes=submit_result.notes)
                self._db._conn.execute(
                    "UPDATE applications SET applied_at = ? WHERE id = ?",
                    (datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S"), app_id),
                )
                self._db._conn.commit()
                if self._notifier is not None:
                    self._notifier.notify(
                        "submitted",
                        job.get("apply_url") or "",
                        job.get("title") or "",
                        job.get("company") or "",
                    )
                logger.info(
                    "Application %s sweep-submitted (job_id=%s adapter=%s)",
                    app_id, job_id, type(adapter).__name__,
                )
                return "submitted"
            elif submit_result.redirect_domain:
                redirect_adapter = self._find_adapter(
                    f"https://{submit_result.redirect_domain}/"
                )
                self._db._conn.execute(
                    "UPDATE applications SET notes = ? WHERE id = ?",
                    (f"cj_redirect:{submit_result.redirect_domain}", app_id),
                )
                self._db._conn.commit()
                if redirect_adapter is not None:
                    logger.info(
                        "submit_awaiting_approval: app_id=%s → awaiting_approval (CJ redirect to %s, adapter %s exists)",
                        app_id, submit_result.redirect_domain, type(redirect_adapter).__name__,
                    )
                    return "awaiting_approval"
                self._db.update_application_state(app_id, "unknown_ats")
                if self._notifier is not None:
                    self._notifier.notify(
                        "unknown_ats",
                        submit_result.redirect_domain,
                        job.get("title") or "",
                        job.get("company") or "",
                    )
                logger.info(
                    "submit_awaiting_approval: app_id=%s → unknown_ats (CJ redirect to %s, no adapter)",
                    app_id, submit_result.redirect_domain,
                )
                return "unknown_ats"
            else:
                logger.warning(
                    "submit_awaiting_approval: adapter returned success=False for app_id=%s: %s",
                    app_id, submit_result.notes,
                )
                return self._handle_submit_failure(
                    app_id, job, submit_result.notes or "success_false"
                )

        finally:
            if _temp_pdf_path is not None:
                _temp_pdf_path.unlink(missing_ok=True)

    def sweep_awaiting_approval(self) -> tuple[int, int]:
        """Submit all awaiting_approval apps now eligible for auto-submit.

        Returns (submitted, failed).  'skipped' and 'awaiting_approval' results
        are not counted as failures — they mean the app is ineligible or the
        adapter is temporarily unavailable.
        """
        submitted = 0
        failed = 0
        for row in self._db.get_awaiting_approval_applications():
            result = self.submit_awaiting_approval(row["id"])
            if result == "submitted":
                submitted += 1
            elif result not in ("skipped", "awaiting_approval"):
                failed += 1
        return submitted, failed

    def _find_adapter(self, apply_url: str) -> "ATSAdapter | None":
        return next((a for a in self._adapters if a.detect(apply_url)), None)

    def _get_pending_application_id(self, job_id: int) -> int | None:
        """Return the most-recent application id in a resumable state for job_id.

        States included:
        - 'pending'        — normal start state
        - 'form_fetched'   — stalled after get_form() before answers resolved
        - 'needs_input'    — user supplied answers; retry without new row
        - 'ready_to_submit' — runner crashed after state transition but before
                              save_application_audit completed; no audit data was
                              saved so a full re-run from the top is required
        """
        rows = self._db._conn.execute(
            "SELECT id FROM applications WHERE job_id = ? AND state IN ('pending', 'form_fetched', 'needs_input', 'ready_to_submit')"
            " ORDER BY id DESC LIMIT 1",
            (job_id,),
        ).fetchone()
        return rows["id"] if rows else None
