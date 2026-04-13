"""
Workday ATS adapter (Phase 3e).

Handles application form discovery for Workday career pages
(*.myworkdayjobs.com and company-hosted Workday instances).

Bot difficulty: Level 2–3 (Cloudflare + React SPA + shadow DOM on some tenants).

Auth: Google SSO via the persistent Chrome profile (~/.envoy/chrome-profile).
No credentials stored in CredentialsStore — log into Workday in Chrome once
via Google and the session persists across restarts. If the session expires,
the adapter raises ATSSessionExpiredError and ApplicationRunner surfaces a
"re-authenticate in Chrome" prompt in the dashboard.

Sessions are tenant-specific — a Google SSO login on one Workday tenant does
NOT carry to another. Re-login in Chrome if a new tenant is encountered.

get_form():
    1. Parse tenant from apply URL hostname
    2. Ensure URL points to the apply flow (appends /apply/applyManually if needed)
    3. Check session via GET /wday/calypso/cxs/candidatehome/{tenant}/careers/userprofile
    4. Login via Playwright if session is expired
    5. Scrape Step 1 (My Information) fields — consistent across all Workday tenants
    6. Scrape any visible Application Questions from the current step
    7. Return a flat FormSpec; question names carry a step prefix
       (e.g. "step1.legalName--firstName", "screening.formField-question1")

submit():
    Fills all steps via Playwright and submits. Steps 1+2 are always re-played
    from scratch on each submit() call because Workday gates later steps until
    the previous ones have been saved via the UI.

Key technical notes:
    - React SPA: no `name` attributes; use `data-automation-id` selectors
    - Always use page.fill() for text inputs — nativeInputValueSetter does NOT
      trigger React synthetic events and leaves form validation broken
    - Dropdown pattern: click the input inside the field container,
      wait for [data-automation-id="promptOption"], click target option
    - Never use #id selectors — React generates IDs like `input-9` that are
      unstable across page renders
    - Each field auto-saves via individual POST endpoints as you interact —
      there is no single form submit for Step 1
    - step prefix convention: "step1." = My Information,
                              "step2." = My Experience,
                              "step3." = Application Questions,
                              "screening." = dynamically scraped questions
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormQuestion, FormSpec

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager

logger = logging.getLogger("envoy.ats.workday")

_NAV_TIMEOUT = 30_000      # ms — Playwright navigation timeout
_SELECTOR_TIMEOUT = 10_000  # ms — element wait timeout
_CF_WAIT_SECONDS = 20       # seconds — max wait for Cloudflare auto-resolution

# ---------------------------------------------------------------------------
# Standard Step 1 (My Information) fields
# ---------------------------------------------------------------------------
# These are consistent across all Workday tenants, confirmed via live research
# on workday.wd5.myworkdayjobs.com (2026-04-09).
# Tuple: (name, label, field_type, required)
_STEP1_QUESTIONS: list[tuple[str, str, str, bool]] = [
    ("step1.source",               "How did you hear about us?",           "multi_value_single_select", False),
    ("step1.previousWorker",       "Have you previously worked here?",     "multi_value_single_select", False),
    ("step1.country",              "Country",                               "multi_value_single_select", True),
    ("step1.legalName--firstName", "First Name",                           "input_text",                True),
    ("step1.legalName--middleName","Middle Name",                          "input_text",                False),
    ("step1.legalName--lastName",  "Last Name",                            "input_text",                True),
    ("step1.addressLine1",         "Address Line 1",                       "input_text",                False),
    ("step1.citySubdivision1",     "City",                                 "input_text",                False),
    ("step1.postalCode",           "Postal Code",                          "input_text",                False),
    ("step1.phoneType",            "Phone Device Type",                    "multi_value_single_select", False),
    ("step1.countryPhoneCode",     "Country Phone Code",                   "multi_value_single_select", False),
    ("step1.phoneNumber",          "Phone Number",                         "input_text",                True),
]

# data-automation-id values already covered by _STEP1_QUESTIONS above —
# used to skip duplicates during dynamic scraping.
_KNOWN_STEP1_IDS: frozenset[str] = frozenset({
    "formField-source",
    "formField-candidateIsPreviousWorker",
    "formField-country",
    "formField-legalName--firstName",
    "formField-legalName--middleName",
    "formField-legalName--lastName",
    "formField-preferredCheck",          # checkbox — no standalone answer needed
    "formField-addressLine1",
    "formField-citySubdivision1",
    "formField-postalCode",
    "formField-phoneType",
    "formField-countryPhoneCode",
    "formField-phoneNumber",
    "formField-extension",
})


# ---------------------------------------------------------------------------
# Adapter
# ---------------------------------------------------------------------------

class WorkdayATSAdapter(ATSAdapter):
    """ATS adapter for Workday career pages (*.myworkdayjobs.com).

    Args:
        browser: BrowserManager instance (shared CDP connection to persistent Chrome).
        credentials: CredentialsStore instance for workday_email / workday_password.
    """

    can_auto_submit = True

    def __init__(self, browser: "BrowserManager") -> None:
        self._browser = browser

    # ------------------------------------------------------------------
    # ATSAdapter interface
    # ------------------------------------------------------------------

    def detect(self, apply_url: str) -> bool:
        host = urlparse(apply_url).netloc.lower()
        return "myworkdayjobs.com" in host or "workday.com" in host

    def get_form(self, job: dict) -> FormSpec:
        """Fetch the Workday application form questions for a job.

        Falls back to the static Step 1 field list if browser navigation fails,
        so ApplicationRunner always gets a usable FormSpec rather than an error.
        """
        try:
            return asyncio.get_event_loop().run_until_complete(
                self._get_form_async(job)
            )
        except (ATSBlockedError, ATSSessionExpiredError):
            raise  # propagate — ApplicationRunner handles these
        except Exception as exc:
            logger.warning(
                "WorkdayATSAdapter.get_form failed (%s) — returning static Step 1 fields",
                exc,
                extra={"phase": "ats", "action": "get_form_error"},
            )
            return _static_form(job.get("id", 0), _parse_tenant(job.get("apply_url", "")))

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        if self._browser is None:
            return ApplicationResult(success=False, notes="BrowserManager required")
        return asyncio.get_event_loop().run_until_complete(
            self._submit_async(job, filled_form)
        )

    # ------------------------------------------------------------------
    # Async implementation
    # ------------------------------------------------------------------

    async def _submit_async(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        apply_url = _ensure_apply_url(job.get("apply_url", ""))
        resume_path = filled_form.resume_path
        answers = filled_form.answers
        job_id = job.get("id", 0)

        if not Path(resume_path).is_file():
            return ApplicationResult(success=False, notes=f"Resume not found: {resume_path}")

        page = await self._browser.get_page()
        await page.goto(apply_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
        await _wait_for_cf(page)
        await _assert_not_blocked(page)
        await self._browser.humanize(page, scroll=False)

        logger.info(
            "WorkdayATSAdapter.submit: starting job_id=%s url=%s",
            job_id, apply_url,
            extra={"phase": "ats", "action": "submit_start", "job_id": job_id},
        )

        try:
            # Step 1 — My Information
            await _fill_step1(page, answers)
            await _advance_step(page)
            logger.debug("Workday submit: step1 complete", extra={"phase": "ats"})

            # Step 2 — My Experience (resume upload + optional cover letter)
            await _fill_step2(page, resume_path, filled_form.cover_letter)
            await _advance_step(page)
            logger.debug("Workday submit: step2 complete", extra={"phase": "ats"})

            # Step 3 — Application Questions (may be absent for some tenants)
            await _fill_step3(page, answers)
            await _advance_step(page)
            logger.debug("Workday submit: step3 complete", extra={"phase": "ats"})

            # Step 4 — Self Identify (EEO) — always attempt, benign if absent
            await _handle_eeo(page)
            await _advance_step(page)
            logger.debug("Workday submit: step4 complete", extra={"phase": "ats"})

            # Step 5 — Review + Submit
            confirmed = await _submit_and_confirm(page)
            if confirmed:
                logger.info(
                    "WorkdayATSAdapter.submit: success job_id=%s",
                    job_id,
                    extra={"phase": "ats", "action": "submit_success", "job_id": job_id},
                )
                return ApplicationResult(success=True, adapter="workday")

            return ApplicationResult(
                success=False,
                notes="Submit clicked but confirmation page not detected",
            )

        except (ATSBlockedError, ATSSessionExpiredError):
            raise
        except Exception as exc:
            logger.warning(
                "WorkdayATSAdapter.submit failed job_id=%s: %s",
                job_id, exc,
                extra={"phase": "ats", "action": "submit_error", "job_id": job_id},
                exc_info=True,
            )
            return ApplicationResult(success=False, notes=str(exc))

    async def _get_form_async(self, job: dict) -> FormSpec:
        apply_url = job.get("apply_url", "")
        job_id = job.get("id", 0)
        tenant = _parse_tenant(apply_url)

        if not tenant:
            logger.warning(
                "WorkdayATSAdapter: cannot parse tenant from URL %r — returning static fields",
                apply_url,
            )
            return _static_form(job_id, None)

        # Ensure URL targets the apply flow (not the job detail page)
        apply_flow_url = _ensure_apply_url(apply_url)

        logger.info(
            "WorkdayATSAdapter.get_form: tenant=%s url=%s",
            tenant,
            apply_flow_url,
            extra={"phase": "ats", "action": "get_form_start", "tenant": tenant},
        )

        page = await self._browser.get_page()

        # Navigate to the apply flow — the persistent Chrome profile carries
        # the Google SSO session automatically. If the session is expired,
        # _assert_not_blocked raises ATSSessionExpiredError so the candidate
        # can re-authenticate manually in Chrome.
        await page.goto(apply_flow_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
        await _wait_for_cf(page)
        await _assert_not_blocked(page)
        await self._browser.humanize(page, scroll=False)

        # Scrape any visible screening/application questions on the current page
        # (questions beyond Step 1 that are dynamically rendered)
        extra_questions = await _scrape_visible_questions(page)

        all_questions = list(_STEP1_QUESTIONS) + extra_questions

        logger.info(
            "WorkdayATSAdapter.get_form complete: tenant=%s step1=%d extra=%d",
            tenant,
            len(_STEP1_QUESTIONS),
            len(extra_questions),
            extra={"phase": "ats", "action": "get_form_complete", "tenant": tenant},
        )

        return FormSpec(
            job_id=job_id,
            ats_type="workday",
            board_token=tenant,
            questions=[
                FormQuestion(
                    name=name,
                    label=label,
                    field_type=ft,
                    required=required,
                    options=[],
                )
                for name, label, ft, required in all_questions
            ],
        )

    # No _login method — auth is maintained by the persistent Chrome profile.
    # The user logged in via Google SSO in Chrome; session cookies persist
    # across restarts via the --user-data-dir Chrome profile.
    # If the session expires, _assert_not_blocked raises ATSSessionExpiredError
    # and ApplicationRunner surfaces a "re-authenticate in Chrome" message.


# ---------------------------------------------------------------------------
# Module-level helpers
# ---------------------------------------------------------------------------

def _parse_tenant(apply_url: str) -> str | None:
    """Extract the Workday tenant identifier from the apply URL hostname.

    Examples:
        cenovus.wd3.myworkdayjobs.com  → "cenovus"
        company.wd5.myworkdayjobs.com  → "company"
        myworkdayjobs.com              → None (no tenant subdomain)
    """
    if not apply_url:
        return None
    try:
        host = urlparse(apply_url).netloc.lower()
        # myworkdayjobs.com pattern: <tenant>.wd<N>.myworkdayjobs.com
        if ".wd" in host and "myworkdayjobs.com" in host:
            return host.split(".")[0]
        # Hosted Workday: <tenant>.workday.com (rare)
        if host.endswith(".workday.com"):
            parts = host.split(".")
            if len(parts) >= 3:
                return parts[0]
    except Exception:
        pass
    return None


def _ensure_apply_url(url: str) -> str:
    """Guarantee the URL points to the Workday apply flow.

    Workday job detail URLs look like:
        https://{tenant}.wd3.myworkdayjobs.com/en-US/{board}/job/{slug}/{id}

    The apply flow is at:
        https://{tenant}.wd3.myworkdayjobs.com/en-US/{board}/job/{slug}/{id}/apply/applyManually

    If the URL already contains "/apply", return as-is.
    """
    if "/apply" in url:
        return url
    return url.rstrip("/") + "/apply/applyManually"


async def _wait_for_cf(page: Any, wait_seconds: int = _CF_WAIT_SECONDS) -> None:
    """Wait out a Cloudflare JS challenge if one is present.

    Cloudflare auto-resolves within ~5s for legitimate Chrome sessions.
    We poll the title and return once the challenge clears or the timeout elapses.
    """
    import asyncio as _asyncio
    deadline = _asyncio.get_event_loop().time() + wait_seconds
    while _asyncio.get_event_loop().time() < deadline:
        title = (await page.title()).lower()
        if "just a moment" not in title and "checking your browser" not in title:
            return
        await _asyncio.sleep(0.8)
    # If still showing CF after timeout, let _assert_not_blocked raise
    pass


async def _assert_not_blocked(page: Any) -> None:
    """Raise ATSSessionExpiredError or ATSBlockedError on unexpected pages."""
    current = page.url.lower()
    title = (await page.title()).lower()

    if any(s in current for s in ("/login", "/signin", "/sign-in")):
        raise ATSSessionExpiredError(
            "workday", f"Workday: redirected to login page — {page.url}"
        )
    if "just a moment" in title or "checking your browser" in title:
        raise ATSBlockedError(
            f"Workday: Cloudflare challenge not resolved — {page.url}"
        )
    if any(t in title for t in ("blocked", "access denied", "403 forbidden")):
        raise ATSBlockedError(
            f"Workday: access blocked — title={title!r} url={page.url}"
        )


async def _scrape_visible_questions(page: Any) -> list[tuple[str, str, str, bool]]:
    """Scrape any form fields visible on the page that are not in _KNOWN_STEP1_IDS.

    Returns a list of (name, label, field_type, required) tuples.
    Used to capture Application Questions if the apply flow has progressed
    past Step 1 before get_form() is called.
    """
    questions: list[tuple[str, str, str, bool]] = []
    try:
        containers = await page.query_selector_all('[data-automation-id^="formField-"]')
        for container in containers:
            automation_id = await container.get_attribute("data-automation-id") or ""
            if not automation_id or automation_id in _KNOWN_STEP1_IDS:
                continue

            # Extract label text
            label = await _extract_label(container, automation_id)

            # Determine field type from DOM structure
            field_type = await _detect_field_type(container)

            # Check required via aria-required attribute on nested input elements
            required = await container.evaluate(
                "el => el.querySelector('[aria-required=\"true\"]') !== null"
            )
            # Asterisk in label is another required signal
            if "*" in label:
                required = True
                label = label.replace("*", "").strip()

            name = f"screening.{automation_id}"
            questions.append((name, label, field_type, required))

    except Exception as exc:
        logger.debug("Workday: question scrape failed: %s", exc)

    return questions


async def _extract_label(container: Any, automation_id: str) -> str:
    """Extract the human-readable label from a Workday form field container."""
    try:
        label_el = await container.query_selector("label")
        if label_el:
            text = (await label_el.inner_text()).strip()
            if text:
                return text
    except Exception:
        pass
    # Fallback: derive from automation-id (e.g. "formField-myQuestion" → "My Question")
    return (
        automation_id
        .replace("formField-", "")
        .replace("--", " ")
        .replace("-", " ")
        .title()
    )


async def _detect_field_type(container: Any) -> str:
    """Detect the Workday field type from the container's DOM structure."""
    try:
        if await container.query_selector("textarea"):
            return "textarea"
        if await container.query_selector(
            '[data-automation-id="multiselectInputContainer"]'
        ):
            return "multi_value_multi_select"
        if await container.query_selector('[data-automation-id="selectWidget"]'):
            return "multi_value_single_select"
        if await container.query_selector(
            '[data-automation-id="multiSelectContainer"]'
        ):
            return "multi_value_single_select"
        if await container.query_selector('input[type="radio"]'):
            return "multi_value_single_select"
        if await container.query_selector('input[type="checkbox"]'):
            return "multi_value_multi_select"
    except Exception:
        pass
    return "input_text"


# ---------------------------------------------------------------------------
# submit() helpers
# ---------------------------------------------------------------------------

# EEO "prefer not to answer" option text variants (case-insensitive substring match)
_EEO_DECLINE_PHRASES: tuple[str, ...] = (
    "prefer not to answer",
    "prefer not to disclose",
    "decline to state",
    "i don't wish",
    "i do not wish",
    "choose not to",
    "not specified",
)

# Confirmation URL signals (any substring match, lower-cased)
_CONFIRM_URL_SIGNALS: tuple[str, ...] = (
    "thankyou",
    "thank-you",
    "confirmation",
    "submitted",
    "success",
)

# Confirmation title signals
_CONFIRM_TITLE_SIGNALS: tuple[str, ...] = (
    "thank you",
    "application submitted",
    "successfully submitted",
    "application received",
)


def _field_id(name: str) -> str:
    """Strip step prefix and normalise to Workday data-automation-id suffix.

    "step1.legalName--firstName"       → "legalName--firstName"
    "screening.formField-question1"    → "question1"
    "step3.formField-myQ"              → "myQ"
    """
    suffix = name.split(".", 1)[-1]           # strip "step1." / "screening." prefix
    return suffix.replace("formField-", "")   # strip redundant "formField-" if present


async def _fill_text_field(page: Any, field_id: str, value: str) -> None:
    """Fill a plain text input or textarea inside a Workday formField container."""
    try:
        container = page.locator(f'[data-automation-id="formField-{field_id}"]')
        inp = container.locator("input, textarea").first
        await inp.click(timeout=_SELECTOR_TIMEOUT)
        await inp.fill(value)   # page.fill() triggers React synthetic events
    except Exception as exc:
        logger.debug("Workday _fill_text_field(%s) skipped: %s", field_id, exc)


async def _fill_dropdown(page: Any, field_id: str, value: str) -> None:
    """Fill a Workday single-select dropdown using the click → promptOption pattern."""
    try:
        container = page.locator(f'[data-automation-id="formField-{field_id}"]')
        await container.locator("input").first.click(timeout=_SELECTOR_TIMEOUT)
        await page.wait_for_selector(
            '[data-automation-id="promptOption"]', timeout=_SELECTOR_TIMEOUT
        )
        options = await page.query_selector_all('[data-automation-id="promptOption"]')
        for opt in options:
            text = (await opt.inner_text()).strip()
            if value.lower() in text.lower():
                await opt.click()
                return
        # No matching option — close the dropdown and leave field as-is
        await page.keyboard.press("Escape")
        logger.debug(
            "Workday _fill_dropdown(%s): no option matched %r", field_id, value
        )
    except Exception as exc:
        logger.debug("Workday _fill_dropdown(%s) skipped: %s", field_id, exc)


async def _advance_step(page: Any) -> None:
    """Click 'Save and Continue' and wait for the next step to load.

    The exact data-automation-id on the footer next-button was confirmed as
    'pageFooter--nextButton' in Workday's standard shell; falls back to the
    first button in the pageFooter container if the primary selector is absent.
    """
    footer = page.locator('[data-automation-id="pageFooter"]')
    btn = footer.locator('[data-automation-id="pageFooter--nextButton"]')
    try:
        await btn.wait_for(state="visible", timeout=_SELECTOR_TIMEOUT)
    except Exception:
        # Fallback: first button in footer
        btn = footer.locator("button").first

    await btn.click()
    await page.wait_for_load_state("domcontentloaded", timeout=_NAV_TIMEOUT)
    await _wait_for_cf(page)
    await _assert_not_blocked(page)


async def _fill_step1(page: Any, answers: list) -> None:
    """Fill Step 1 — My Information fields from the resolved answers."""
    # Build lookup: field_id → value
    answer_map: dict[str, str] = {}
    for a in answers:
        if a.name.startswith("step1."):
            fid = _field_id(a.name)
            answer_map[fid] = str(a.value) if not isinstance(a.value, list) else (a.value[0] if a.value else "")

    # Defaults for fields that the resolver may leave empty
    answer_map.setdefault("candidateIsPreviousWorker", "No")
    answer_map.setdefault("source", "Other")

    for name, _label, field_type, _required in _STEP1_QUESTIONS:
        fid = _field_id(name)
        value = answer_map.get(fid)
        if not value:
            continue
        if field_type == "input_text":
            await _fill_text_field(page, fid, value)
        elif field_type in ("multi_value_single_select", "multi_value_multi_select"):
            await _fill_dropdown(page, fid, value)


async def _fill_step2(page: Any, resume_path: str, cover_letter: str | None) -> None:
    """Fill Step 2 — My Experience: resume upload + optional cover letter."""
    # Resume upload — try automation-id first, then generic file input
    try:
        upload_input = page.locator('[data-automation-id="file-upload-input"]')
        if not await upload_input.is_visible(timeout=3_000):
            upload_input = page.locator('input[type="file"]').first
        await upload_input.set_input_files(resume_path)
        # Brief pause — Workday OCRs the CV and may pre-fill work history fields
        await page.wait_for_timeout(2_500)
    except Exception as exc:
        logger.warning("Workday _fill_step2: resume upload failed: %s", exc)

    # Cover letter — many tenants omit this field; skip if not present
    if cover_letter:
        try:
            cl_field = page.locator(
                '[data-automation-id*="coverLetter"] textarea, '
                '[data-automation-id*="cover-letter"] textarea, '
                '[data-automation-id*="coverLetter"] input[type="file"]'
            ).first
            if await cl_field.is_visible(timeout=2_000):
                tag = await cl_field.evaluate("el => el.tagName.toLowerCase()")
                if tag == "textarea":
                    await cl_field.fill(cover_letter)
                else:
                    # File upload path — write to a temp file and upload
                    import tempfile
                    with tempfile.NamedTemporaryFile(
                        suffix=".txt", delete=False, mode="w", encoding="utf-8"
                    ) as tmp:
                        tmp.write(cover_letter)
                        tmp_path = tmp.name
                    await cl_field.set_input_files(tmp_path)
        except Exception as exc:
            logger.debug("Workday _fill_step2: cover letter skipped: %s", exc)


async def _fill_step3(page: Any, answers: list) -> None:
    """Fill Step 3 — Application Questions (screening.* answers)."""
    for a in answers:
        if not a.name.startswith("screening."):
            continue
        fid = _field_id(a.name)
        value = str(a.value) if not isinstance(a.value, list) else (a.value[0] if a.value else "")
        if not value:
            continue

        # Detect field type from DOM
        try:
            container = page.locator(f'[data-automation-id="formField-{fid}"]')
            if not await container.is_visible(timeout=2_000):
                continue
            field_type = await _detect_field_type(container)
        except Exception:
            field_type = "input_text"

        if field_type in ("multi_value_single_select", "multi_value_multi_select"):
            await _fill_dropdown(page, fid, value)
        else:
            await _fill_text_field(page, fid, value)


async def _handle_eeo(page: Any) -> None:
    """Step 4 — Self Identify: click 'prefer not to answer' for every EEO radio group."""
    try:
        radio_groups = await page.query_selector_all('[role="radiogroup"]')
        for group in radio_groups:
            labels = await group.query_selector_all("label")
            for label in labels:
                text = (await label.inner_text()).lower()
                if any(phrase in text for phrase in _EEO_DECLINE_PHRASES):
                    await label.click()
                    break
    except Exception as exc:
        logger.debug("Workday _handle_eeo skipped: %s", exc)


async def _submit_and_confirm(page: Any) -> bool:
    """Click the final submit button on the Review page and wait for confirmation."""
    try:
        # The Review page footer has the same next-button pattern;
        # on some tenants it may be labelled "Submit" with a distinct automation-id
        footer = page.locator('[data-automation-id="pageFooter"]')
        btn = footer.locator(
            '[data-automation-id="pageFooter--nextButton"], '
            '[data-automation-id="submitButton"]'
        ).first
        await btn.click()
    except Exception as exc:
        logger.warning("Workday _submit_and_confirm: submit click failed: %s", exc)
        return False

    # Wait for confirmation URL
    try:
        await page.wait_for_url(
            lambda url: any(s in url.lower() for s in _CONFIRM_URL_SIGNALS),
            timeout=25_000,
        )
        return True
    except Exception:
        pass

    # Fallback: check page title
    try:
        title = (await page.title()).lower()
        return any(s in title for s in _CONFIRM_TITLE_SIGNALS)
    except Exception:
        return False


def _static_form(job_id: int, tenant: str | None) -> FormSpec:
    """Return a FormSpec with only the statically known Step 1 fields.

    Used as a fallback when browser navigation fails — ensures ApplicationRunner
    always receives a usable FormSpec rather than an exception.
    """
    return FormSpec(
        job_id=job_id,
        ats_type="workday",
        board_token=tenant,
        questions=[
            FormQuestion(
                name=name,
                label=label,
                field_type=ft,
                required=required,
                options=[],
            )
            for name, label, ft, required in _STEP1_QUESTIONS
        ],
    )
