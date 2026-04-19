"""
Greenhouse ATS adapter.

Fetches application form questions from boards.greenhouse.io using the public
Greenhouse Board API. No authentication required — pure httpx, no Playwright.

get_form():
    GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{id}?questions=true
    Returns a FormSpec with all custom screening questions.

submit():
    Playwright-based (BrowserManager). The Greenhouse job board UI is a React
    SPA served by job-boards.greenhouse.io. Submissions go through a Remix action
    that proxies to boards.greenhouse.io server-to-server; the public
    boards.greenhouse.io endpoint requires nested bracket params which CloudFront
    WAF blocks from external callers. Playwright fills the form by element ID
    (IDs match API question name fields exactly) and clicks submit.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import urlparse

import httpx

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import (
    ApplicationResult,
    FilledForm,
    FormQuestion,
    FormSpec,
    QuestionOption,
)

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager
    from envoy.email.gmail_client import GmailClient

logger = logging.getLogger("envoy.ats.greenhouse")

_API_BASE = "https://boards-api.greenhouse.io/v1/boards"
_TIMEOUT = 20.0
_NAV_TIMEOUT = 30_000  # ms

# File field names — included in FormSpec, resolved via L1 profile mappings,
# submitted as file uploads (resume) or plain text (cover_letter_text).
_FILE_FIELDS = {"resume", "resume_text", "cover_letter", "cover_letter_text"}

# Greenhouse API field types → FormQuestion field_type
_TYPE_MAP: dict[str, str] = {
    "input_text": "input_text",
    "textarea": "textarea",
    "input_file": "input_file",
    "multi_value_single_select": "multi_value_single_select",
    "multi_value_multi_select": "multi_value_multi_select",
}

# Bot-detection / unavailability signals in page URL or title
_BLOCKED_URL_SIGNALS = ("cf-challenge", "blocked", "captcha", "access-denied")
_BLOCKED_TITLE_SIGNALS = ("just a moment", "checking your browser", "access denied", "blocked")
_UNAVAILABLE_SIGNALS = ("404", "not found", "no longer available", "posting not found")


class GreenhouseAdapter(ATSAdapter):
    """ATS adapter for Greenhouse job boards (boards.greenhouse.io).

    Args:
        browser: BrowserManager for Playwright-based form submission.
                 Required for submit(); optional for get_form() which is pure httpx.
        gmail_client: GmailClient used to retrieve the email verification code
                 that Greenhouse sends to the applicant's email address before
                 allowing final form submission.  Without it, submissions that
                 trigger the verification step will fail (success=False).
    """

    can_auto_submit = True
    source_name = "greenhouse"

    def __init__(
        self,
        browser: "BrowserManager | None" = None,
        gmail_client=None,
    ) -> None:
        self._browser = browser
        self._gmail = gmail_client

    def detect(self, apply_url: str) -> bool:
        return "boards.greenhouse.io" in apply_url

    def get_form(self, job: dict) -> FormSpec:
        """Fetch the Greenhouse application form questions for a job."""
        apply_url = job.get("apply_url", "")
        slug, job_id = _parse_apply_url(apply_url)

        url = f"{_API_BASE}/{slug}/jobs/{job_id}?questions=true"
        logger.debug(
            "GreenhouseAdapter.get_form: url=%r",
            url,
            extra={"phase": "ats", "action": "get_form", "slug": slug, "job_id": job_id},
        )

        try:
            response = httpx.get(url, timeout=_TIMEOUT)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(
                f"Greenhouse questions API returned HTTP {exc.response.status_code} for {url}"
            ) from exc
        except httpx.RequestError as exc:
            raise RuntimeError(f"Greenhouse questions API request failed: {exc}") from exc

        data = response.json()
        questions = _parse_questions(data.get("questions", []))

        logger.info(
            "GreenhouseAdapter.get_form: slug=%r job_id=%s questions=%d",
            slug,
            job_id,
            len(questions),
            extra={"phase": "ats", "action": "get_form_complete", "slug": slug},
        )
        return FormSpec(
            job_id=int(job_id),
            ats_type="greenhouse",
            board_token=slug,
            questions=questions,
        )

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Submit a Greenhouse application via Playwright form-fill.

        Navigates to the apply URL (redirects to job-boards.greenhouse.io),
        fills each question field by its element ID (which matches the API
        question name), uploads the resume, and clicks submit.
        """
        if self._browser is None:
            return ApplicationResult(
                success=False,
                notes="GreenhouseAdapter.submit requires a BrowserManager — "
                      "pass browser= to the constructor",
            )
        return asyncio.get_event_loop().run_until_complete(
            self._submit_async(job, filled_form)
        )

    # ── Async implementation ──────────────────────────────────────────────────

    async def _submit_async(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        apply_url = job.get("apply_url", "")
        job_db_id = job.get("id")

        page = await self._browser.get_page()  # type: ignore[union-attr]
        await page.goto(apply_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
        await _check_gh_page_ok(page, apply_url)

        # Wait for the React SPA to render the form — domcontentloaded fires before
        # React hydrates the inputs.  #first_name is present on every Greenhouse
        # application form; waiting for it ensures all field IDs are in the DOM.
        try:
            await page.wait_for_selector("#first_name", timeout=15_000)
        except Exception:
            pass  # non-standard form — proceed anyway

        # Wait for Greenhouse to fetch presigned S3 upload fields before we try
        # to upload files.  The page fires an XHR to /uncacheable_attributes/presigned_fields
        # shortly after load; without this the React upload component is not ready
        # and calling its onChange raises "Cannot read properties of undefined (reading 'uploadFile')".
        try:
            await page.wait_for_response(
                lambda r: "presigned_fields" in r.url, timeout=10_000
            )
        except Exception:
            pass  # not all forms have file upload fields

        logger.debug(
            "GreenhouseAdapter._submit_async: loaded %r job_id=%s",
            page.url,
            job_db_id,
            extra={"phase": "ats", "action": "submit_navigate"},
        )

        # Dismiss any auto-opened dropdowns (e.g. intl-tel-input phone picker)
        await page.keyboard.press("Escape")

        cover_letter_tmp: tempfile.NamedTemporaryFile | None = None
        try:
            for ans in filled_form.answers:
                name = ans.name
                value = str(ans.value) if not isinstance(ans.value, list) else ans.value

                if name == "resume":
                    # Handled separately after the loop
                    continue
                elif name == "cover_letter":
                    # Handled separately after the loop
                    continue
                elif name == "cover_letter_text":
                    await _try_fill(page, f"#{name}", filled_form.cover_letter or str(value))
                elif name == "resume_text":
                    await _try_fill(page, f"#{name}", str(value))
                elif name == "candidate-location":
                    await _fill_location_autocomplete(page, str(value))
                else:
                    # Detect field type from the FormSpec if available
                    ftype = _get_field_type(filled_form, name)
                    if ftype in ("multi_value_single_select", "multi_value_multi_select"):
                        await _fill_select(page, name, value)
                    else:
                        await _try_fill(page, f"#{name}", str(value))

            # Upload resume
            resume_path = filled_form.resume_path
            if resume_path and Path(resume_path).is_file():
                resume_el = page.locator("#resume")
                if await resume_el.count():
                    await resume_el.set_input_files(resume_path)
                    # Trigger the React onChange handler so the component uploads
                    # the file to S3 via Greenhouse's presigned URL.  Plain
                    # set_input_files() sets el.files but doesn't fire the React
                    # synthetic onChange — we have to call it via the fiber props.
                    await _trigger_react_file_change(page, "resume")
                    logger.debug(
                        "GreenhouseAdapter: uploaded resume %r job_id=%s",
                        resume_path, job_db_id,
                        extra={"phase": "ats", "action": "upload_resume"},
                    )
                else:
                    logger.warning(
                        "GreenhouseAdapter: #resume element not found on page job_id=%s url=%r",
                        job_db_id, page.url,
                        extra={"phase": "ats", "action": "upload_resume_miss"},
                    )
            else:
                logger.warning(
                    "GreenhouseAdapter: resume_path missing or not found on disk job_id=%s path=%r",
                    job_db_id, resume_path,
                    extra={"phase": "ats", "action": "upload_resume_miss"},
                )

            # Cover letter — prefer text field, fall back to file upload
            if filled_form.cover_letter:
                cl_text_el = page.locator("#cover_letter_text")
                if await cl_text_el.count():
                    await _try_fill(page, "#cover_letter_text", filled_form.cover_letter)
                else:
                    cl_file_el = page.locator("#cover_letter")
                    if await cl_file_el.count():
                        cover_letter_tmp = tempfile.NamedTemporaryFile(
                            suffix=".txt", delete=False, mode="w", encoding="utf-8"
                        )
                        cover_letter_tmp.write(filled_form.cover_letter)
                        cover_letter_tmp.flush()
                        await cl_file_el.set_input_files(cover_letter_tmp.name)
                        await _trigger_react_file_change(page, "cover_letter")

            # Wait for S3 file uploads to complete before submitting.
            # Greenhouse uploads resume/cover_letter to S3 asynchronously after
            # the React onChange fires — submitting immediately can produce
            # "resume is required" validation errors even after a successful upload.
            await page.wait_for_timeout(3_000)

            # Submit (first click — may trigger email verification prompt)
            import time as _time
            submit_ts_ms = int(_time.time() * 1000)
            await page.click("button[type='submit']")

            # Greenhouse may require the applicant to prove humanness via an
            # 8-character code sent to the form's email address.  Detect the
            # prompt and enter the code automatically using Gmail.
            await page.wait_for_timeout(4_000)
            email_for_form = next(
                (str(a.value) for a in filled_form.answers if a.name == "email"), None
            )
            verification_handled = await _handle_greenhouse_verification(
                page, self._gmail, email_for_form, job_db_id,
                submitted_after_ms=submit_ts_ms,
            )
            if not verification_handled:
                logger.debug(
                    "GreenhouseAdapter: no verification step detected (or could not handle) job_id=%s",
                    job_db_id,
                    extra={"phase": "ats", "action": "verify_skip"},
                )

            # Wait for confirmation — URL contains /confirmation or thank-you signals.
            # Allow extra time when verification was handled (second submit + server-side
            # code validation adds latency).
            confirm_timeout = 25_000 if verification_handled else 15_000
            try:
                await page.wait_for_url("**/confirmation**", timeout=confirm_timeout)
                confirmed = True
            except Exception:
                confirmed = False

            if not confirmed:
                # Fallback checks
                current_url = page.url.lower()
                title = (await page.title()).lower()
                confirmed = (
                    "confirmation" in current_url
                    or "thank" in current_url
                    or "thank" in title
                    or "application submitted" in title
                )

            if not confirmed:
                # Log any visible validation error messages to help debug fill issues
                try:
                    error_els = page.locator("[class*='error'], [class*='invalid'], [aria-invalid='true']")
                    error_count = await error_els.count()
                    if error_count:
                        errors = []
                        for i in range(min(error_count, 10)):
                            txt = await error_els.nth(i).inner_text()
                            if txt.strip():
                                errors.append(txt.strip())
                        if errors:
                            logger.warning(
                                "GreenhouseAdapter: validation errors on page job_id=%s: %s",
                                job_db_id, errors,
                                extra={"phase": "ats", "action": "submit_validation_errors"},
                            )
                except Exception:
                    pass

            if confirmed:
                logger.info(
                    "GreenhouseAdapter: submitted job_id=%s url=%r",
                    job_db_id, page.url,
                    extra={"phase": "ats", "action": "submit_success"},
                )
                return ApplicationResult(success=True, adapter="greenhouse")
            else:
                logger.warning(
                    "GreenhouseAdapter: no confirmation after submit job_id=%s url=%r",
                    job_db_id, page.url,
                    extra={"phase": "ats", "action": "submit_no_confirmation"},
                )
                return ApplicationResult(
                    success=False,
                    notes=f"No confirmation page after submit — final URL: {page.url}",
                )

        except ATSBlockedError:
            raise
        except Exception as exc:
            logger.warning(
                "GreenhouseAdapter._submit_async: error job_id=%s: %s",
                job_db_id, exc,
                extra={"phase": "ats", "action": "submit_error"},
                exc_info=True,
            )
            return ApplicationResult(success=False, notes=str(exc))
        finally:
            if cover_letter_tmp is not None:
                try:
                    Path(cover_letter_tmp.name).unlink(missing_ok=True)
                except Exception:
                    pass


# ── Internal helpers ──────────────────────────────────────────────────────────


def _parse_apply_url(apply_url: str) -> tuple[str, str]:
    """Extract (slug, job_id) from a boards.greenhouse.io apply URL.

    Expected format: https://boards.greenhouse.io/{slug}/jobs/{job_id}
    """
    try:
        parsed = urlparse(apply_url)
        segments = [s for s in parsed.path.split("/") if s]
        # segments: [slug, "jobs", job_id]
        if len(segments) >= 3 and segments[1] == "jobs":
            return segments[0], segments[2]
    except Exception:
        pass
    raise ValueError(f"Cannot parse Greenhouse apply URL: {apply_url!r}")


def _parse_questions(raw_questions: list[dict]) -> list[FormQuestion]:
    """Map Greenhouse API question dicts to list[FormQuestion].

    Skips input_hidden fields (browser-populated lat/lng/location fields).
    """
    questions: list[FormQuestion] = []
    for q in raw_questions:
        label = q.get("label", "")
        required = bool(q.get("required", False))
        for f in q.get("fields", []):
            name = f.get("name", "")
            raw_type = f.get("type", "input_text")

            # Skip hidden fields — browser-only, not submittable programmatically
            if raw_type == "input_hidden":
                continue

            # File fields are included — resolved via L1 mappings in the resolver
            # (resume → profile.resume_path, cover_letter → profile cover letter)
            # submit() detects input_file answers and opens them for multipart upload

            field_type = _TYPE_MAP.get(raw_type, "input_text")
            options = [
                QuestionOption(label=v.get("label", ""), value=str(v.get("value", "")))
                for v in f.get("values", [])
            ]
            questions.append(
                FormQuestion(
                    name=name,
                    label=label,
                    field_type=field_type,
                    required=required,
                    options=options,
                )
            )
    return questions


def _get_field_type(filled_form: FilledForm, name: str) -> str:
    """Return the field_type for a question name from the form spec."""
    for q in filled_form.form_spec.questions:
        if q.name == name:
            return q.field_type
    return "input_text"


async def _try_fill(page, selector: str, value: str) -> None:
    """Fill a text/textarea field if the element exists; silently skip if not found.

    Uses the native HTMLInputElement value setter + synthetic input/change events
    so React controlled inputs register the new value in their internal state.
    Plain Playwright fill() bypasses the React synthetic event system and leaves
    the internal state empty, causing validation errors on submit.
    """
    try:
        el = page.locator(selector)
        if not await el.count():
            return
        await el.click()
        await el.fill(value)
        # Force React to register the change via native value setter + event dispatch
        await el.evaluate(
            """(el, v) => {
                const nativeInputValueSetter = Object.getOwnPropertyDescriptor(
                    window.HTMLInputElement.prototype, 'value'
                );
                const nativeTextAreaValueSetter = Object.getOwnPropertyDescriptor(
                    window.HTMLTextAreaElement.prototype, 'value'
                );
                const setter = nativeInputValueSetter
                    ? nativeInputValueSetter.set
                    : nativeTextAreaValueSetter && nativeTextAreaValueSetter.set;
                if (setter) setter.call(el, v);
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
            }""",
            value,
        )
    except Exception as exc:
        logger.debug(
            "GreenhouseAdapter._try_fill: could not fill %r: %s",
            selector, exc,
            extra={"phase": "ats", "action": "fill_skip"},
        )


async def _fill_select(page, field_name: str, value: str | list) -> None:
    """Handle a single- or multi-select field rendered as a React combobox.

    Greenhouse renders select questions as combobox inputs (react-select).
    Intl-tel-input (iti) phone pickers can be open at the same time, polluting
    `[role='option']` with 240+ country entries.  We scope option lookups to
    the field-specific react-select listbox (#react-select-{name}-listbox) to
    avoid false matches.

    Strategy:
      1. Dismiss any open dropdowns (Escape) before interacting.
      2. Click the `.select__control` container (not the inner input) so the
         dropdown opens cleanly.
      3. Wait for the specific listbox element (#react-select-{name}-listbox).
      4. Click the matching option within that listbox.
    """
    try:
        # Find the control container that wraps the field-specific react-select input
        ctrl_el = page.locator(".select__control").filter(
            has=page.locator(f"#{field_name}")
        )
        if not await ctrl_el.count():
            # Fallback: try clicking the input directly
            ctrl_el = page.locator(f"#{field_name}")
            if not await ctrl_el.count():
                return

        # Dismiss any already-open dropdowns (e.g. iti phone picker)
        await page.keyboard.press("Escape")

        # Scroll the control into view and click it via Playwright (auto-scrolls)
        await ctrl_el.first.scroll_into_view_if_needed()
        await ctrl_el.first.click()

        # Wait for the field-specific listbox — react-select uses a predictable ID
        listbox_id = f"react-select-{field_name}-listbox"
        try:
            await page.wait_for_selector(f"#{listbox_id}", timeout=3_000)
        except Exception:
            # Fallback: any listbox/option
            await page.wait_for_selector("[role='listbox'], [role='option']", timeout=2_000)

        values = [value] if isinstance(value, str) else value
        for v in values:
            # Scope option search to the field-specific listbox when available
            listbox_el = page.locator(f"#{listbox_id}")
            if await listbox_el.count():
                opt = listbox_el.get_by_role("option", name=v, exact=True)
                if not await opt.count():
                    opt = listbox_el.get_by_role("option", name=v)
            else:
                opt = page.get_by_role("option", name=v, exact=True)
                if not await opt.count():
                    opt = page.get_by_role("option", name=v)

            if await opt.count():
                await opt.first.click()
                logger.debug(
                    "GreenhouseAdapter._fill_select: selected %r for field %r",
                    v, field_name,
                    extra={"phase": "ats", "action": "select_option_click"},
                )
            else:
                logger.debug(
                    "GreenhouseAdapter._fill_select: option %r not found for field %r",
                    v, field_name,
                    extra={"phase": "ats", "action": "select_option_miss"},
                )
        # Close the dropdown if still open
        await page.keyboard.press("Escape")
    except Exception as exc:
        logger.debug(
            "GreenhouseAdapter._fill_select: field=%r value=%r error=%s",
            field_name, value, exc,
            extra={"phase": "ats", "action": "fill_select_error"},
        )


async def _fill_location_autocomplete(page, city: str) -> None:
    """Fill the Greenhouse built-in location autocomplete (#candidate-location).

    The field uses a react-select autocomplete that fetches suggestions as the
    user types. We type the city, wait for at least one option to appear, then
    click it. Falls back to accepting the typed text if no suggestions appear.
    """
    try:
        el = page.locator("#candidate-location")
        if not await el.count():
            return
        await el.scroll_into_view_if_needed()
        await el.click()
        await el.fill(city)
        await el.evaluate(
            """(el, v) => {
                const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set;
                if (setter) setter.call(el, v);
                el.dispatchEvent(new Event('input', { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
            }""",
            city,
        )
        # Wait for autocomplete suggestions
        try:
            await page.wait_for_selector(
                "#react-select-candidate-location-listbox [role='option']",
                timeout=4_000,
            )
            opt = page.locator(
                "#react-select-candidate-location-listbox [role='option']"
            ).first
            if await opt.count():
                await opt.click()
                logger.debug(
                    "GreenhouseAdapter._fill_location_autocomplete: selected suggestion for %r",
                    city,
                    extra={"phase": "ats", "action": "location_autocomplete_click"},
                )
                return
        except Exception:
            pass
        # Fallback: accept typed text via Enter
        await el.press("Enter")
        logger.debug(
            "GreenhouseAdapter._fill_location_autocomplete: typed %r (no suggestion)",
            city,
            extra={"phase": "ats", "action": "location_autocomplete_enter"},
        )
    except Exception as exc:
        logger.debug(
            "GreenhouseAdapter._fill_location_autocomplete: city=%r error=%s",
            city, exc,
            extra={"phase": "ats", "action": "location_autocomplete_error"},
        )


async def _trigger_react_file_change(page, input_id: str) -> None:
    """Fire the React synthetic onChange for a file input after set_input_files().

    Playwright's set_input_files() sets el.files and dispatches a DOM change
    event, but Greenhouse's React file-upload component ignores the raw DOM
    event and instead calls an internal uploadFile() handler through React's
    synthetic onChange.  Walking the React fiber to call that prop directly
    triggers the S3 presigned-URL upload that the form requires.
    """
    await page.evaluate(
        """(id) => {
            const el = document.getElementById(id);
            if (!el || el.files.length === 0) return;
            const fiberKey = Object.keys(el).find(
                k => k.startsWith('__reactFiber') || k.startsWith('__reactInternalInstance')
            );
            if (!fiberKey) return;
            let fiber = el[fiberKey];
            for (let i = 0; fiber && i < 50; i++) {
                const props = fiber.pendingProps || fiber.memoizedProps;
                if (props && typeof props.onChange === 'function') {
                    props.onChange({
                        target: el,
                        currentTarget: el,
                        bubbles: true,
                        preventDefault: () => {},
                        stopPropagation: () => {},
                        nativeEvent: { target: el },
                        type: 'change',
                    });
                    return;
                }
                fiber = fiber.return;
            }
        }""",
        input_id,
    )


_VERIFICATION_SIGNALS = (
    "verification code was sent",
    "security code",
    "confirm you're a human",
    "enter the 8-character",
    "to submit your application, enter",
)
_GREENHOUSE_VERIFICATION_SENDERS = (
    "no-reply@greenhouse.io",
    "noreply@greenhouse.io",
    "notifications@greenhouse.io",
    "no-reply@greenhouse.com",
)
_VERIFY_POLL_INTERVAL = 5   # seconds between Gmail polls
_VERIFY_POLL_MAX = 18       # max polls (≈ 90 seconds total — Greenhouse emails often take 60-120 s)


async def _handle_greenhouse_verification(
    page, gmail_client, applicant_email: str | None, job_db_id,
    submitted_after_ms: int | None = None,
) -> bool:
    """Detect and handle Greenhouse's human-verification step.

    After clicking "Submit application", Greenhouse may show a prompt asking
    the applicant to enter an 8-character code that was emailed to them.  This
    function:
      1. Checks whether the verification prompt is visible on the page.
      2. If yes, polls Gmail for the code (up to ~30 s).
      3. Enters the code into the 8 split-character inputs and clicks submit again.

    ``submitted_after_ms`` is the Unix timestamp in milliseconds at the moment
    the first submit was clicked — only emails received after this time are
    accepted as valid.  This prevents stale codes from previous attempts being
    re-used.

    Returns True if the verification was successfully handled, False if the
    verification prompt was not found (normal path) or could not be completed
    (no Gmail client or code not received in time).
    """
    import asyncio as _asyncio
    import re
    import time as _time

    if submitted_after_ms is None:
        submitted_after_ms = int(_time.time() * 1000) - 60_000  # default: last 60 s

    # Check if the verification prompt appeared
    page_text = await page.evaluate("() => document.body.innerText.toLowerCase()")
    has_prompt = any(s in page_text for s in _VERIFICATION_SIGNALS)
    if not has_prompt:
        return False

    logger.info(
        "GreenhouseAdapter: email verification required job_id=%s email=%r",
        job_db_id, applicant_email,
        extra={"phase": "ats", "action": "verify_detected"},
    )

    if gmail_client is None:
        logger.warning(
            "GreenhouseAdapter: verification required but no Gmail client — cannot auto-verify job_id=%s",
            job_db_id,
            extra={"phase": "ats", "action": "verify_no_gmail"},
        )
        return False

    # Poll Gmail for the verification code.
    # Only accept emails received AFTER the submit click to avoid stale codes
    # from previous attempts (each submit generates a new unique code).
    code: str | None = None
    for attempt in range(_VERIFY_POLL_MAX):
        if attempt > 0:
            await _asyncio.sleep(_VERIFY_POLL_INTERVAL)
        try:
            query = "from:greenhouse newer_than:5m"
            messages = gmail_client.search_messages(query, max_results=10)
            for msg in messages:
                # Check the message's internal date (ms since epoch)
                internal_date = int(msg.get("internalDate", 0))
                if internal_date < submitted_after_ms:
                    continue  # email predates this submit — skip stale code
                snippet = msg.get("snippet", "")
                for raw_text in [snippet, _extract_message_text(msg)]:
                    # Greenhouse template: "...your application: {CODE} After..."
                    # Search for the code in context first; fall back to any 8-char token.
                    match = re.search(
                        r'application[:\s]+([A-Za-z0-9]{8})\b',
                        raw_text, re.IGNORECASE,
                    ) or re.search(
                        r'code[:\s]+([A-Za-z0-9]{8})\b',
                        raw_text, re.IGNORECASE,
                    )
                    if match:
                        code = match.group(1)
                        logger.info(
                            "GreenhouseAdapter: found verification code on attempt %d job_id=%s",
                            attempt + 1, job_db_id,
                            extra={"phase": "ats", "action": "verify_code_found"},
                        )
                        break
                if code:
                    break
        except Exception as exc:
            logger.debug(
                "GreenhouseAdapter: Gmail poll attempt %d failed: %s",
                attempt + 1, exc,
                extra={"phase": "ats", "action": "verify_poll_error"},
            )

        if code:
            break

    if not code:
        logger.warning(
            "GreenhouseAdapter: verification code not found in Gmail within %ds job_id=%s",
            _VERIFY_POLL_MAX * _VERIFY_POLL_INTERVAL, job_db_id,
            extra={"phase": "ats", "action": "verify_timeout"},
        )
        return False

    # Enter the code — Greenhouse renders the 8-char code as 8 separate
    # single-character inputs with IDs security-input-0 … security-input-7.
    split_inputs = [page.locator(f"#security-input-{i}") for i in range(8)]
    split_counts = [await el.count() for el in split_inputs]
    if all(split_counts) and len(code) == 8:
        for i, ch in enumerate(code):
            await split_inputs[i].fill(ch)
        await page.wait_for_timeout(500)
        submit_btn = page.locator("button[type='submit']:not([disabled])")
        if not await submit_btn.count():
            # Button may take a moment to enable after all chars are entered
            await page.wait_for_timeout(1_000)
            submit_btn = page.locator("button[type='submit']")
        if await submit_btn.count():
            await submit_btn.first.click()
            logger.info(
                "GreenhouseAdapter: entered verification code and resubmitted job_id=%s",
                job_db_id,
                extra={"phase": "ats", "action": "verify_submitted"},
            )
            return True
    else:
        # Fallback: single text input (future Greenhouse form change)
        code_field = (
            page.locator("input[placeholder*='security' i], input[placeholder*='code' i]")
            .or_(page.locator("input[aria-label*='security' i], input[aria-label*='code' i]"))
            .or_(page.locator("input[id*='security' i]"))
        )
        if await code_field.count():
            await code_field.first.fill(code)
            await page.wait_for_timeout(500)
            submit_btn = page.locator("button[type='submit']:not([disabled])")
            if await submit_btn.count():
                await submit_btn.first.click()
                logger.info(
                    "GreenhouseAdapter: entered verification code (single field) and resubmitted job_id=%s",
                    job_db_id,
                    extra={"phase": "ats", "action": "verify_submitted"},
                )
                return True

    logger.warning(
        "GreenhouseAdapter: could not find security code input field job_id=%s",
        job_db_id,
        extra={"phase": "ats", "action": "verify_no_field"},
    )
    return False


def _extract_message_text(msg: dict) -> str:
    """Extract plain text from a Gmail message dict."""
    import base64

    def _walk_parts(parts: list) -> str:
        for part in parts:
            mime = part.get("mimeType", "")
            if mime == "text/plain":
                data = part.get("body", {}).get("data", "")
                if data:
                    try:
                        return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="ignore")
                    except Exception:
                        pass
            sub = part.get("parts", [])
            if sub:
                result = _walk_parts(sub)
                if result:
                    return result
        return ""

    payload = msg.get("payload", {})
    parts = payload.get("parts", [])
    if parts:
        return _walk_parts(parts)
    # Single-part message
    data = payload.get("body", {}).get("data", "")
    if data:
        try:
            import base64
            return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="ignore")
        except Exception:
            pass
    return ""


async def _check_gh_page_ok(page, apply_url: str) -> None:
    """Raise ATSBlockedError or ATSSessionExpiredError on unexpected pages."""
    current = page.url.lower()
    title = (await page.title()).lower()

    if any(s in current for s in _BLOCKED_URL_SIGNALS) or any(
        s in title for s in _BLOCKED_TITLE_SIGNALS
    ):
        raise ATSBlockedError(
            f"Greenhouse: bot detection or access denied — url={page.url!r} title={title!r}"
        )
    if any(s in title for s in _UNAVAILABLE_SIGNALS) or "404" in current:
        raise ATSBlockedError(
            f"Greenhouse: job listing unavailable — url={page.url!r}"
        )
