"""
ApplicationRunner — Phase 4 core.

Drives a single job from state 'pending' through to 'submitted' or 'needs_input'.

Caller responsibilities:
    1. Create an application row with state='pending' via db.create_application(job_id)
    2. Call runner.run(job_id) — the runner looks up the most-recent pending application
       for that job_id and drives it forward.

State machine (forward-only):
    pending → form_fetched → ready_to_submit → submitted
                           ↘ needs_input
    needs_input → ready_to_submit  (when user resolves blocked questions externally)

One application failing never crashes others — exceptions are caught, logged,
and returned as the string "failed".
"""

from __future__ import annotations

import asyncio
import json
import logging
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from envoy.ats.resolver import AnswerResolver
from envoy.ats.schemas import FilledForm

if TYPE_CHECKING:
    from envoy.ats.base import ATSAdapter
    from envoy.candidate.profile import CandidateProfile
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.application.runner")


class ApplicationRunner:
    """Orchestrates a single application end-to-end."""

    def __init__(
        self,
        db: "DatabaseTracker",
        candidate: "CandidateProfile",
        adapters: list["ATSAdapter"],
        llm_client=None,
        browser=None,
    ) -> None:
        self._db = db
        self._candidate = candidate
        self._adapters = adapters
        self._llm = llm_client
        self._browser = browser

    def run(self, job_id: int) -> str:
        """Drive a job from 'pending' to 'submitted' or 'needs_input'.

        Returns the final state string, or 'failed' on unexpected error.
        """
        try:
            return self._run_inner(job_id)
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
        if adapter is None and self._browser:
            resolved = self._resolve_apply_url(job)
            if resolved and resolved != apply_url:
                apply_url = resolved
                adapter = self._find_adapter(apply_url)
        if adapter is None:
            raise ValueError(f"No ATS adapter matched apply_url={apply_url!r}")

        # 4. Fetch form → form_fetched
        logger.info("Fetching form for job_id=%s via %s", job_id, type(adapter).__name__)
        form_spec = adapter.get_form(job)
        self._db.update_application_state(app_id, "form_fetched")

        # 5. Resolve answers
        resolver = AnswerResolver(self._db, self._candidate, self._llm)
        answers, blocked = resolver.resolve_form(form_spec, job, app_id=app_id)

        # 6. Blocked questions → needs_input
        if blocked:
            blocked_dicts = []
            for q in blocked:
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
                    }
                )
            self._db.save_blocked_questions(app_id, job_id, blocked_dicts)
            self._db.update_application_state(app_id, "needs_input")
            logger.info(
                "Application %s needs_input — %d blocked question(s)", app_id, len(blocked)
            )
            return "needs_input"

        # 7. Tailor resume (best-effort — falls back to original on any failure)
        tailored_resume_path = self._candidate.resume_path or ""
        _temp_pdf_path: Path | None = None
        _selected_projects: list[dict] = []
        _tailored_cv: dict | None = None
        try:
            if self._llm and self._candidate.resume_path:
                structured = self._db.load_resume_structured()
                if structured:
                    from envoy.resume.tailor import select_projects, tailor
                    from envoy.resume.renderer import render_pdf
                    items = [dict(r) for r in self._db.get_portfolio_items()]
                    _selected_projects = select_projects(items, job, self._llm)
                    _tailored_cv = tailor(structured, job, None, _selected_projects, self._llm)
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
        except Exception:
            logger.warning(
                "Resume tailoring failed for job_id=%s, using original",
                job_id,
                exc_info=True,
            )

        # 8. Generate cover letter (best-effort — falls back to None on any failure)
        # Only generate if we have a tailored CV to ground the content; without it
        # the model has no concrete experience to draw from and will hallucinate.
        cover_letter_text: str | None = None
        if self._llm and _tailored_cv is not None:
            try:
                from envoy.resume.cover_letter import generate_cover_letter
                cover_letter_text = generate_cover_letter(
                    job, None, self._candidate, _selected_projects, _tailored_cv, self._llm
                )
                logger.info("Cover letter generated for job_id=%s", job_id)
                self._db._conn.execute(
                    "UPDATE applications SET cover_letter = ? WHERE id = ?",
                    (cover_letter_text, app_id),
                )
                self._db._conn.commit()
            except Exception:
                logger.warning(
                    "Cover letter generation failed for job_id=%s", job_id, exc_info=True
                )

        # 9. Inject cover letter into form answers if a matching textarea field exists
        if cover_letter_text:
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

        # 10. Build FilledForm → ready_to_submit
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

            # 11. Submit
            logger.info("Submitting application %s for job_id=%s", app_id, job_id)
            result = adapter.submit(job, filled)

            if result.success:
                self._db.save_application_audit(app_id, filled, _tailored_cv)
                self._db.update_application_state(
                    app_id,
                    "submitted",
                    external_id=result.external_id,
                    adapter=result.adapter,
                )
                logger.info(
                    "Application %s submitted (external_id=%s)", app_id, result.external_id
                )
                return "submitted"

            raise RuntimeError(
                f"Adapter {result.adapter} returned success=False: {result.notes}"
            )
        finally:
            if _temp_pdf_path is not None:
                _temp_pdf_path.unlink(missing_ok=True)

    def _resolve_apply_url(self, job: dict) -> str | None:
        """Attempt to resolve an opaque redirect apply_url using the listing page.

        Currently handles remoteok.com/l/{id} redirects — the real employer ATS
        URL is only revealed by JavaScript when the Apply button is clicked.

        Uses the listing page URL stored in jobs.url, opens it in Playwright,
        captures the popup URL on Apply click, then persists the result so future
        runs never need the browser again.

        Returns the resolved URL, or None if resolution fails or is not applicable.
        """
        listing_url = (job.get("url") or "").strip()
        if not listing_url or "remoteok.com" not in listing_url.lower():
            return None
        logger.info(
            "Attempting apply_url resolution for job_id=%s via listing page", job["id"]
        )
        try:
            resolved = asyncio.get_event_loop().run_until_complete(
                self._resolve_apply_url_async(listing_url)
            )
        except Exception:
            logger.warning(
                "apply_url resolution failed for job_id=%s", job["id"], exc_info=True
            )
            return None
        if not resolved or "remoteok.com" in resolved.lower():
            logger.warning(
                "apply_url resolution for job_id=%s returned unresolvable URL %r",
                job["id"], resolved,
            )
            return None
        from envoy.discovery.ats_classifier import classify_ats
        new_ats_type = classify_ats(resolved)
        self._db.update_job_ats_type(job["id"], resolved, new_ats_type)
        logger.info(
            "Resolved apply_url for job_id=%s: %r → %r (ats_type=%r)",
            job["id"], job.get("apply_url"), resolved, new_ats_type,
        )
        return resolved

    async def _resolve_apply_url_async(self, listing_url: str) -> str | None:
        """Load the listing page in Playwright and extract the real apply URL.

        Strategy:
        1. Check for a direct href on the Apply button (no click needed).
        2. Fall back to clicking Apply and capturing the popup URL.
        """
        page = await self._browser.get_page()
        await page.goto(listing_url, wait_until="networkidle", timeout=20_000)

        # Fast path: href is already rendered in the DOM
        apply_el = await page.query_selector("a.apply[href], a[data-url]")
        if apply_el:
            href = (
                await apply_el.get_attribute("href")
                or await apply_el.get_attribute("data-url")
                or ""
            )
            if href.startswith("http") and "remoteok.com" not in href.lower():
                return href

        # Slow path: click Apply and capture the popup tab URL
        btn = await page.query_selector("a.apply, button.apply, [class*='apply-button']")
        if btn is None:
            return None
        try:
            async with page.expect_popup(timeout=8_000) as popup_info:
                await btn.click()
            popup = await popup_info.value
            return popup.url
        except Exception:
            return None

    def _find_adapter(self, apply_url: str) -> "ATSAdapter | None":
        return next((a for a in self._adapters if a.detect(apply_url)), None)

    def _get_pending_application_id(self, job_id: int) -> int | None:
        """Return the most-recent application id in state 'pending' or 'needs_input' for job_id.

        'needs_input' is included so the orchestrator can retry an existing application
        after the user supplies answers — no new application row is created for retries.
        """
        rows = self._db._conn.execute(
            "SELECT id FROM applications WHERE job_id = ? AND state IN ('pending', 'needs_input')"
            " ORDER BY id DESC LIMIT 1",
            (job_id,),
        ).fetchone()
        return rows["id"] if rows else None
