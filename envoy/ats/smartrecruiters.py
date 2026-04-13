"""
SmartRecruiters ATS adapter.

Uses Playwright (via BrowserManager) to navigate the oneclick-ui apply flow,
extract the server-injected form configuration, and fill + submit applications.

Architecture notes
------------------
The SmartRecruiters apply flow uses an Angular SPA hosted at
jobs.smartrecruiters.com/oneclick-ui/.  The page is protected by DataDome
(both the HTML and the backend API), so pure httpx cannot be used.

The server injects a ``window.__OC_CONTEXT__`` object into the page HTML that
contains everything needed to drive the application:
  - ``screeningConfiguration.questions`` — screening question definitions
  - ``company.*`` — company identifiers
  - ``job.*`` — job metadata
  - ``publicationUuid`` — used in the submission API URL

Form steps
----------
1. Personal info page  (standard fields: firstName, lastName, email, phone …)
2. Screening page  (``/screening`` route — custom questions from
   ``screeningConfiguration.questions``)

Submission
----------
``POST jobs.smartrecruiters.com/oneclick-ui/api/company/{companyId}/publication/{pubUuid}/application``

The payload is a JSON body built by the Angular app; it includes a Seon fraud-
detection session token generated at runtime.  Because of this, submission
must also be done via Playwright (fill-and-click) rather than a direct API call.

Question type mapping (from __OC_CONTEXT__):
  radio       → multi_value_single_select  (Yes/No implicit, or explicit options)
  text        → input_text
  textarea    → textarea
  currency    → input_text
  select      → multi_value_single_select
  multiselect → multi_value_multi_select
  date        → input_text
  number      → input_text

Bot detection: DataDome (Level 2 — passes with persistent Chrome session cookies)
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import TYPE_CHECKING
from urllib.parse import urlparse

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import (
    FormQuestion,
    FormSpec,
    QuestionOption,
)

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager
    from envoy.ats.schemas import ApplicationResult, FilledForm

logger = logging.getLogger("envoy.ats.smartrecruiters")

_ONECLICK_HOST = "jobs.smartrecruiters.com"
_CONTEXT_READY_TIMEOUT = 30_000  # ms to wait for __OC_CONTEXT__ to appear

# oneclick-ui question types → FormQuestion.field_type
_SR_TYPE_MAP: dict[str, str] = {
    "radio":       "multi_value_single_select",
    "text":        "input_text",
    "textarea":    "textarea",
    "currency":    "input_text",
    "select":      "multi_value_single_select",
    "multiselect": "multi_value_multi_select",
    "date":        "input_text",
    "number":      "input_text",
}

# Standard personal-info questions present on every SR application.
_STANDARD_QUESTIONS: list[FormQuestion] = [
    FormQuestion(name="firstName",    label="First Name",  field_type="input_text", required=True),
    FormQuestion(name="lastName",     label="Last Name",   field_type="input_text", required=True),
    FormQuestion(name="email",        label="Email",       field_type="input_text", required=True),
    FormQuestion(name="phoneNumber",  label="Phone",       field_type="input_text", required=False),
    FormQuestion(name="web.linkedIn", label="LinkedIn",    field_type="input_text", required=False),
    FormQuestion(name="web.portfolio",label="Portfolio",   field_type="input_text", required=False),
    FormQuestion(name="resume",       label="Resume",      field_type="input_file", required=True),
]

_LOGIN_URL_SIGNALS = ("/login", "/sign-in", "/signin", "/auth/")
_LOGIN_TITLE_SIGNALS = ("log in", "sign in", "login")

_SUBMIT_NAV_TIMEOUT  = 30_000
_SPA_HYDRATE_TIMEOUT = 15_000
_CONFIRM_TIMEOUT     = 20_000

_SUCCESS_URL_SIGNALS  = ("/confirmation", "/success", "/thank", "/submitted")
_NEXT_BTN_SELECTORS   = (
    "button[data-test='btn-next'], button:has-text('Next'), button:has-text('Continue'), "
    "spl-button[aria-label*='Next'], spl-button:has-text('Next'), spl-button:has-text('Continue')"
)
_SUBMIT_BTN_SELECTORS = (
    "button[data-test='btn-submit'], button[type='submit']:has-text('Submit'), "
    "button:has-text('Submit Application'), "
    "spl-button:has-text('Submit'), spl-button:has-text('Apply')"
)


async def _check_sr_page_ok(page: object) -> None:
    """Raise ATSSessionExpiredError if the page is a login redirect."""
    current = getattr(page, "url", "").lower()
    if any(s in current for s in _LOGIN_URL_SIGNALS):
        raise ATSSessionExpiredError(
            "smartrecruiters", f"SmartRecruiters: redirected to login page — {page.url}"  # type: ignore[attr-defined]
        )
    title = (await page.title()).lower()  # type: ignore[attr-defined]
    if any(t in title for t in _LOGIN_TITLE_SIGNALS):
        raise ATSSessionExpiredError(
            "smartrecruiters", f"SmartRecruiters: login page detected — title={title!r}"
        )


async def _fill_spl(page: object, name: str, value: str, *, confirm: bool = False) -> None:
    """Fill a spl-input web component by its host ``name`` attribute.

    Drops into the shadow root to set the value via the native HTMLInputElement
    setter and dispatches bubbling input/change events to trigger Angular validation.

    confirm=True targets the second match with the same name (confirm-email field).
    Silently skips if the element is absent or value is empty.
    """
    if not value:
        return
    host = page.locator(f"spl-input[name='{name}']")  # type: ignore[attr-defined]
    if not await host.count():
        return
    target = host.nth(1) if confirm else host.first
    await target.evaluate(
        """(el, v) => {
            const input = el.shadowRoot && el.shadowRoot.querySelector('input');
            if (!input) return;
            const setter = Object.getOwnPropertyDescriptor(
                HTMLInputElement.prototype, 'value'
            )?.set;
            if (setter) setter.call(input, v);
            input.dispatchEvent(new Event('input',  { bubbles: true }));
            input.dispatchEvent(new Event('change', { bubbles: true }));
        }""",
        value,
    )


async def _upload_resume(page: object, resume_path: str, filename: str | None) -> None:
    """Set the hidden file input for the resume upload."""
    import pathlib
    import shutil
    import tempfile

    src = pathlib.Path(resume_path)
    if not src.exists():
        logger.warning("SmartRecruiters: resume not found at %s", resume_path)
        return
    if filename and src.name != filename:
        tmp = pathlib.Path(tempfile.mkdtemp()) / filename
        shutil.copy2(src, tmp)
        upload_path = tmp
    else:
        upload_path = src
    file_input = page.locator("input[type='file']").first  # type: ignore[attr-defined]
    if await file_input.count():
        await file_input.set_input_files(str(upload_path))
        await page.wait_for_timeout(2_000)  # type: ignore[attr-defined]


async def _click_next(page: object) -> None:
    """Advance from personal info to the screening step.

    No-op if no Next button is present (single-page form variant).
    """
    try:
        btn = page.locator(_NEXT_BTN_SELECTORS).first  # type: ignore[attr-defined]
        if await btn.count():
            await btn.click(timeout=8_000)
            await page.wait_for_timeout(1_500)  # type: ignore[attr-defined]
    except Exception:
        pass


async def _fill_screening_question(page: object, question: "FormQuestion", value: object) -> None:
    """Fill a single screening question by field type.

    SR renders screening components as spl-* web components with the question's
    __OC_CONTEXT__ ID as the ``name`` attribute.  Selectors are validated on first
    live run — add a body outerHTML debug log if any type fails to fill.
    """
    q_id = question.name
    ft   = question.field_type

    if ft in ("input_text", "textarea"):
        await _fill_spl(page, q_id, str(value))
        # Fallback: plain <textarea>
        if not await page.locator(f"spl-input[name='{q_id}']").count():  # type: ignore[attr-defined]
            ta = page.locator(f"textarea[name='{q_id}']")  # type: ignore[attr-defined]
            if await ta.count():
                await ta.fill(str(value))

    elif ft == "multi_value_single_select":
        target, clicked = str(value), False
        for sel in (
            f"spl-radio-group[name='{q_id}'] spl-radio-button[value='{target}']",
            f"[name='{q_id}'] [value='{target}']",
            f"label:has-text('{target}')",
        ):
            el = page.locator(sel).first  # type: ignore[attr-defined]
            if await el.count():
                await el.click(timeout=4_000)
                clicked = True
                break
        if not clicked:
            sel_el = page.locator(f"select[name='{q_id}']")  # type: ignore[attr-defined]
            if await sel_el.count():
                await sel_el.select_option(value=target)

    elif ft == "multi_value_multi_select":
        vals = value if isinstance(value, list) else [value]
        for v in vals:
            for sel in (f"[name='{q_id}'] [value='{v}']", f"label:has-text('{v}')"):
                el = page.locator(sel).first  # type: ignore[attr-defined]
                if await el.count():
                    await el.click(timeout=4_000)
                    break


class SmartRecruitersATSAdapter(ATSAdapter):
    """Playwright-driven ATS adapter for SmartRecruiters oneclick-ui."""

    can_auto_submit = True

    def __init__(self, browser: "BrowserManager") -> None:
        self._browser = browser

    # ------------------------------------------------------------------
    # ATSAdapter interface
    # ------------------------------------------------------------------

    def detect(self, apply_url: str) -> bool:
        lower = apply_url.lower()
        return (
            "jobs.smartrecruiters.com" in lower
            or "careers.smartrecruiters.com" in lower
        )

    def get_form(self, job: dict) -> FormSpec:
        """Navigate to the apply URL and extract the form spec from __OC_CONTEXT__."""
        return asyncio.run(self._async_get_form(job))

    # ------------------------------------------------------------------
    # Async implementation
    # ------------------------------------------------------------------

    async def _async_get_form(self, job: dict) -> FormSpec:
        apply_url = job.get("apply_url", "")
        company_id, posting_id = _parse_sr_url(apply_url)

        logger.debug(
            "SmartRecruitersATSAdapter.get_form: navigating to %r",
            apply_url,
            extra={"phase": "ats", "action": "get_form", "company_id": company_id},
        )

        page = await self._browser.get_page()
        try:
            # The oneclick-ui Angular SPA does not render after a Playwright goto()
            # reload — DataDome/Angular serves a blank page on programmatic reload.
            # Strategy: scan all open browser pages for one that already has
            # __OC_CONTEXT__ loaded for this publication URL.  If found, use it
            # directly.  Only fall back to goto() when no loaded page exists.
            target_path = apply_url.split("?")[0]
            loaded_page = await _find_loaded_sr_page(
                self._browser, target_path
            )
            if loaded_page is not None:
                page = loaded_page
                logger.info(
                    "SmartRecruitersATSAdapter.get_form: reusing loaded SR page at %r",
                    page.url,  # type: ignore[attr-defined]
                    extra={"phase": "ats", "action": "reuse_page"},
                )
            else:
                await _navigate_to_sr_page(page, apply_url, timeout=30_000)
            await _check_sr_page_ok(page)

            # Wait for Angular app to inject __OC_CONTEXT__
            try:
                await page.wait_for_function(
                    "() => window.__OC_CONTEXT__ && "
                    "window.__OC_CONTEXT__.screeningConfiguration !== undefined",
                    timeout=_CONTEXT_READY_TIMEOUT,
                )
            except Exception:
                logger.warning(
                    "SmartRecruiters: __OC_CONTEXT__ did not appear within %dms for %r",
                    _CONTEXT_READY_TIMEOUT,
                    apply_url,
                    extra={"phase": "ats", "action": "context_timeout"},
                )
                # Return standard questions only if context unavailable
                return FormSpec(
                    job_id=job.get("id", 0),
                    ats_type="smartrecruiters",
                    board_token=f"{company_id}/{posting_id}",
                    questions=list(_STANDARD_QUESTIONS),
                )

            context_json: str = await page.evaluate(
                """() => {
                    const ctx = window.__OC_CONTEXT__;
                    return JSON.stringify({
                        publicationUuid: ctx.publicationUuid,
                        companyIdentifier: ctx.company && ctx.company.companyIdentifier,
                        questions: ctx.screeningConfiguration
                            ? ctx.screeningConfiguration.questions
                            : []
                    });
                }"""
            )
            context = json.loads(context_json)

        finally:
            pass  # keep the page open for potential submit()

        raw_questions: list[dict] = context.get("questions") or []
        screener_questions = _parse_questions(raw_questions)
        questions = list(_STANDARD_QUESTIONS) + screener_questions

        pub_uuid = context.get("publicationUuid") or posting_id
        board_token = f"{company_id}/{pub_uuid}"

        logger.info(
            "SmartRecruitersATSAdapter.get_form: company=%r posting=%r "
            "pub_uuid=%r screener=%d total=%d",
            company_id, posting_id, pub_uuid, len(screener_questions), len(questions),
            extra={"phase": "ats", "action": "get_form_complete"},
        )
        return FormSpec(
            job_id=job.get("id", 0),
            ats_type="smartrecruiters",
            board_token=board_token,
            questions=questions,
        )

    def submit(self, job: dict, filled_form: "FilledForm") -> "ApplicationResult":
        return asyncio.run(self._submit_async(job, filled_form))

    async def _submit_async(self, job: dict, filled_form: "FilledForm") -> "ApplicationResult":
        from envoy.ats.schemas import ApplicationResult
        from envoy.browser.manager import BrowserManager as _BM

        apply_url = job.get("apply_url", "")
        answers   = {fa.name: fa.value for fa in filled_form.answers}
        page      = await self._browser.get_page()

        # Prefer a page that already has the SR form loaded (spl-input present).
        # Reloading via CDP causes a blank-page regression on the oneclick-ui SPA.
        target_path = apply_url.split("?")[0]
        loaded_page = await _find_loaded_sr_page(self._browser, target_path)
        if loaded_page is not None:
            page = loaded_page
            logger.info(
                "SmartRecruitersATSAdapter.submit: reusing loaded SR page at %r",
                page.url,  # type: ignore[attr-defined]
                extra={"phase": "ats", "action": "reuse_page"},
            )
        else:
            await _navigate_to_sr_page(page, apply_url, timeout=_SUBMIT_NAV_TIMEOUT)
        await _BM.humanize(page)
        await _check_sr_page_ok(page)

        try:
            await page.wait_for_selector("spl-input", timeout=_SPA_HYDRATE_TIMEOUT)
        except Exception:
            raise ATSBlockedError(f"SmartRecruiters: SPA did not hydrate at {apply_url}")

        # Personal info
        await _fill_spl(page, "firstName",     answers.get("firstName", ""))
        await _fill_spl(page, "lastName",      answers.get("lastName", ""))
        await _fill_spl(page, "email",         answers.get("email", ""))
        await _fill_spl(page, "email",         answers.get("email", ""), confirm=True)
        await _fill_spl(page, "phoneNumber",   answers.get("phoneNumber", ""))
        await _fill_spl(page, "web.linkedIn",  answers.get("web.linkedIn", ""))
        await _fill_spl(page, "web.portfolio", answers.get("web.portfolio", ""))

        if filled_form.resume_path:
            await _upload_resume(page, filled_form.resume_path, filled_form.attachment_filename)

        await _click_next(page)

        # Screening questions (all non-standard names)
        standard_names = {q.name for q in _STANDARD_QUESTIONS}
        for q in filled_form.form_spec.questions:
            if q.name in standard_names:
                continue
            val = answers.get(q.name)
            if val is not None:
                await _fill_screening_question(page, q, val)

        # Submit
        try:
            await page.locator(_SUBMIT_BTN_SELECTORS).first.click(timeout=8_000)
        except Exception:
            return ApplicationResult(
                success=False, notes="Submit button not found", adapter="smartrecruiters"
            )

        # Confirmation
        try:
            await page.wait_for_url(
                lambda url: any(s in url.lower() for s in _SUCCESS_URL_SIGNALS),
                timeout=_CONFIRM_TIMEOUT,
            )
            logger.info(
                "SmartRecruitersATSAdapter.submit: success job_id=%s", job.get("id"),
                extra={"phase": "ats", "action": "submit_success"},
            )
            return ApplicationResult(success=True, adapter="smartrecruiters")
        except Exception:
            title = (await page.title()).lower()
            if any(s in title for s in ("thank", "submitted", "success", "received")):
                logger.info(
                    "SmartRecruitersATSAdapter.submit: success (title match) job_id=%s",
                    job.get("id"),
                    extra={"phase": "ats", "action": "submit_success"},
                )
                return ApplicationResult(success=True, adapter="smartrecruiters")
            return ApplicationResult(
                success=False,
                notes="No confirmation detected after submit click",
                adapter="smartrecruiters",
            )


# ── Internal helpers ──────────────────────────────────────────────────────────


async def _navigate_to_sr_page(page: object, apply_url: str, *, timeout: int = 30_000) -> None:
    """Navigate to a SmartRecruiters oneclick-ui page without triggering blank-page.

    DataDome/Angular returns a blank page when CDP ``Page.navigate`` arrives with
    no SmartRecruiters referrer.  Strategy:
      1. If the page is NOT already on SR, do a warm-up goto() to the SR jobs root
         so the next hop has the right referer + established session cookies.
      2. From within SR, do a second CDP goto() to the oneclick-ui URL — SR→SR
         navigation looks like a normal in-site visit to DataDome.
      3. Wait for ``load`` state (not just domcontentloaded) so that client-side
         Angular routing has time to stabilise before we inspect the page.
    """
    current_url: str = getattr(page, "url", "")

    if "smartrecruiters.com" not in current_url.lower():
        await page.goto(  # type: ignore[attr-defined]
            "https://jobs.smartrecruiters.com/",
            wait_until="domcontentloaded",
            timeout=timeout,
        )
        await asyncio.sleep(2.0)

    # Second hop: SR-internal CDP navigation with SR referer
    await page.goto(apply_url, wait_until="domcontentloaded", timeout=timeout)  # type: ignore[attr-defined]
    # Extra settle time: Angular router does additional client-side navigation
    # after domcontentloaded; give it a moment before we inspect the page.
    await asyncio.sleep(2.0)


async def _find_loaded_sr_page(browser: object, target_path: str) -> object | None:
    """Return an open browser page that has __OC_CONTEXT__ loaded for target_path.

    Playwright goto() on the oneclick-ui SPA causes a blank-page regression
    (DataDome/Angular doesn't re-render on programmatic reload).  This helper
    finds a page the user already navigated to manually, avoiding the reload.
    Returns None if no such page exists.
    """
    try:
        ctx = browser._browser.contexts[0]  # type: ignore[attr-defined]
        for p in ctx.pages:
            try:
                if target_path not in p.url.split("?")[0]:
                    continue
                has_ctx = await p.evaluate(
                    "() => !!(window.__OC_CONTEXT__ && "
                    "window.__OC_CONTEXT__.screeningConfiguration !== undefined)"
                )
                if has_ctx:
                    return p
            except Exception:
                continue
    except Exception:
        pass
    return None


def _parse_sr_url(apply_url: str) -> tuple[str, str]:
    """Extract (companyIdentifier, postingIdOrUuid) from a SmartRecruiters URL.

    Handles:
      https://jobs.smartrecruiters.com/{companyId}/{postingId}[-title]
      https://jobs.smartrecruiters.com/{companyId}/{postingId}[-title]?oga=true
      https://jobs.smartrecruiters.com/oneclick-ui/company/{companyId}/publication/{uuid}
    """
    try:
        parsed = urlparse(apply_url)
        segments = [s for s in parsed.path.split("/") if s]

        # oneclick-ui URL: /oneclick-ui/company/{companyId}/publication/{uuid}
        if "oneclick-ui" in segments:
            try:
                co_idx = segments.index("company")
                pu_idx = segments.index("publication")
                return segments[co_idx + 1], segments[pu_idx + 1]
            except (ValueError, IndexError):
                pass

        # Standard URL: /{companyId}/{postingId}[-title-slug]
        if len(segments) >= 2:
            # The posting ID may be prefixed with digits before a dash
            posting_segment = segments[1]
            # Strip title slug: "744000118333897-some-title" → "744000118333897"
            posting_id = posting_segment.split("-")[0] if "-" in posting_segment else posting_segment
            return segments[0], posting_id

        if len(segments) == 1:
            raise ValueError(
                f"SmartRecruiters apply URL has no posting ID: {apply_url!r}"
            )
    except ValueError:
        raise
    except Exception:
        pass
    raise ValueError(f"Cannot parse SmartRecruiters apply URL: {apply_url!r}")


def _extract_sr_options(q: dict) -> list["QuestionOption"]:
    """Extract answer options from an SR __OC_CONTEXT__ question dict.

    SR stores options nested under q["fields"][0]["questionsFieldValues"] with
    each entry having {"fieldValue": "<uuid>", "label": "<text>"}.  The legacy
    top-level "answerOptions" key is also checked as a fallback.
    """
    # Primary location: nested fields[0].questionsFieldValues
    fields = q.get("fields") or q.get("questionsFields") or []
    if fields:
        raw = fields[0].get("questionsFieldValues") or fields[0].get("values") or []
        if raw:
            return [
                QuestionOption(
                    label=str(opt.get("label", "")),
                    value=str(opt.get("fieldValue") or opt.get("id", "")),
                )
                for opt in raw
            ]
    # Fallback: top-level answerOptions (older SR API shape)
    raw = q.get("answerOptions") or []
    return [
        QuestionOption(label=str(opt.get("label", "")), value=str(opt.get("id", "")))
        for opt in raw
    ]


def _parse_questions(raw_questions: list[dict]) -> list[FormQuestion]:
    """Map oneclick-ui screeningConfiguration.questions to list[FormQuestion]."""
    questions: list[FormQuestion] = []
    for q in raw_questions:
        q_id = q.get("id", "")
        label = q.get("label", "")
        required = bool(q.get("required", False))
        sr_type = (q.get("type") or "text").lower()
        field_type = _SR_TYPE_MAP.get(sr_type, "input_text")

        if sr_type in ("select", "multiselect"):
            options = _extract_sr_options(q)
        elif sr_type == "radio":
            options = _extract_sr_options(q)
            if not options:
                # Implicit Yes/No radio
                options = [
                    QuestionOption(label="Yes", value="true"),
                    QuestionOption(label="No",  value="false"),
                ]
        else:
            options = []

        if not q_id:
            continue  # skip malformed questions

        questions.append(
            FormQuestion(
                name=q_id,
                label=label,
                field_type=field_type,
                required=required,
                options=options,
            )
        )
    return questions
