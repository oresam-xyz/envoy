"""
Indeed ATS adapter — SmartApply automation via persistent Chrome session.

Apply flow:
  1. get_form()  — navigates to viewjob?jk={jk}, clicks the Apply button, and
                   waits for SmartApply to open as a full-page navigation to
                   smartapply.indeed.com.  Raises ATSSessionExpiredError if the
                   user is not logged into Indeed (iaBackPress appears instead).
                   On success stores the jk in FormSpec.board_token.

  2. submit()    — navigates to viewjob, clicks Apply, then steps through the
                   SmartApply pages on the main page (full-page navigation flow):
                     form/profile-location    → confirm/fill address
                     form/resume-selection-*  → select uploaded CV or upload new
                     form/* (qualifications)  → LLM-answer screening questions
                     form/review or post-apply → confirm success
                   Returns ApplicationResult(success=True) on confirmation.

Session prerequisite (one-time):
  Log into za.indeed.com in the persistent Chrome profile (~/.envoy/chrome-profile).
  The discovery adapter uses the same profile — just open Chrome with the profile
  and sign in.  The session cookie persists across restarts.

SmartApply opens as a full-page navigation to smartapply.indeed.com when the
user is logged in.  The intermediate URL is:
  /beta/indeedapply/applybyapplyablejobid?indeedApplyableJobId=<uuid>&...
which then redirects to the first form step (typically form/profile-location).

External-ATS jobs (employer uses their own ATS, not SmartApply):
  Clicking Apply adds ?from=iaBackPress to the viewjob URL instead of
  navigating to SmartApply.  get_form() returns board_token=None; submit()
  returns success=False; the application stays in awaiting_approval.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlparse

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.ats.indeed")

_VIEWJOB_BASE = "https://za.indeed.com/viewjob?jk={jk}"

_NAV_TIMEOUT    = 20_000   # ms — page.goto() timeout
_SA_WAIT_MS     = 12_000   # ms — wait for SmartApply full-page navigation after click
_STEP_TIMEOUT   = 15_000   # ms — wait for each SmartApply step to navigate
_SUBMIT_TIMEOUT = 25_000   # ms — final submit + confirmation wait

# Cloudflare challenge titles (same set as discovery adapter)
_CF_TITLES = frozenset({"just a moment", "checking your browser", "attention required", "one more step"})
_CF_WAIT_TIMEOUT = 90.0  # seconds

_CF_BUTTON_SELECTORS = [
    "#challenge-form input[type='button']",
    "input[type='button'][value*='Verify']",
    "input[type='button'][value*='verify']",
    "#challenge-stage input[type='button']",
    "button#challenge-button",
]

# SmartApply domain — full-page navigation destination after clicking Apply
_SA_DOMAIN = "smartapply.indeed.com"

# URL suffix Indeed adds to the viewjob page when SmartApply is dismissed
# (external ATS, or user not logged in)
_SA_BACKPRESS = "iaBackPress"

# SmartApply form step URL fragments
_STEP_LOCATION      = "profile-location"
_STEP_RESUME        = "resume-selection"
_STEP_REVIEW        = "apply-review"
_STEP_POST_APPLY    = "post-apply"

_SUCCESS_URL_SIGNALS   = ("post-apply", "/applied", "/confirmation", "/thank", "/complete")
_SUCCESS_TITLE_SIGNALS = ("application submitted", "successfully applied", "thank you", "application complete")

# Selectors for the Next / Continue / Submit button — tried in order, first match wins.
# Specific data-testid selectors first since some pages have multiple invisible Continue buttons.
_NEXT_BTN_SELECTORS = [
    '[data-testid="continue-button"]',
    'button[data-testid*="next"]',
    'button[data-testid*="submit"]',
    'button[data-testid*="continue"]',
    'button:has-text("Continue")',
    'button:has-text("Next")',
    'button:has-text("Submit your application")',
    'button:has-text("Submit")',
    'button[type="submit"]',
]


class IndeedATSAdapter(ATSAdapter):
    """Playwright-based SmartApply adapter for za.indeed.com.

    Args:
        browser: BrowserManager — shared CDP connection to the persistent Chrome profile.
        db: DatabaseTracker — used to load the candidate profile for form filling.
    """

    can_auto_submit = True
    source_name = "indeed"

    def __init__(
        self,
        browser: "BrowserManager | None" = None,
        db: "DatabaseTracker | None" = None,
    ) -> None:
        self._browser = browser
        self._db = db

    def detect(self, apply_url: str) -> bool:
        return "indeed.com" in (apply_url or "").lower()

    def get_form(self, job: dict) -> FormSpec:
        if self._browser is None:
            logger.warning("IndeedATSAdapter: BrowserManager not injected — returning stub FormSpec")
            return FormSpec(
                job_id=int(job.get("id", 0)),
                ats_type="indeed",
                board_token=None,
                questions=[],
            )
        return asyncio.run(self._get_form_async(job))

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        board_token = (
            filled_form.form_spec.board_token if filled_form.form_spec else None
        )
        if not board_token:
            logger.info(
                "IndeedATSAdapter: no board_token (external ATS or get_form skipped) — staying awaiting_approval job_id=%s",
                job.get("id"),
            )
            return ApplicationResult(
                success=False,
                notes="external-ats: no SmartApply token captured in get_form",
                adapter="indeed",
            )
        if self._browser is None:
            return ApplicationResult(success=False, notes="no browser", adapter="indeed")

        return asyncio.run(self._submit_async(job, filled_form, board_token))

    # ── Async implementation ──────────────────────────────────────────────

    async def _get_form_async(self, job: dict) -> FormSpec:
        apply_url = job.get("apply_url", "")
        job_id = int(job.get("id", 0))

        parsed = urlparse(apply_url)
        jk = parse_qs(parsed.query).get("jk", [None])[0]
        if not jk:
            logger.warning("IndeedATSAdapter: could not extract jk from apply_url=%r", apply_url)
            return FormSpec(job_id=job_id, ats_type="indeed", board_token=None, questions=[])

        viewjob_url = _VIEWJOB_BASE.format(jk=jk)
        page = await self._browser.get_page()  # type: ignore[union-attr]

        # Auto-accept any "Leave site?" beforeunload dialogs so we can navigate freely
        page.on("dialog", lambda d: asyncio.ensure_future(d.accept()))

        await page.goto(viewjob_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
        await self._wait_for_cf(page)
        await asyncio.sleep(1.0)

        btn = page.locator('button[aria-label*="Apply" i][id]')
        try:
            await btn.first.wait_for(state="visible", timeout=8000)
        except Exception:
            pass

        if not await btn.count():
            logger.warning(
                "IndeedATSAdapter: Apply button not found jk=%s — job may be expired or external", jk
            )
            return FormSpec(job_id=job_id, ats_type="indeed", board_token=None, questions=[])

        await btn.first.click()

        # Wait for SmartApply full-page navigation
        sa_loaded = await self._wait_for_smartapply(page, timeout_ms=_SA_WAIT_MS)

        if not sa_loaded:
            raise ATSSessionExpiredError(
                "indeed",
                "SmartApply did not open — either not logged into za.indeed.com in "
                "the persistent Chrome profile, or this job uses an external ATS. "
                "Log into Indeed in Chrome (~/.envoy/chrome-profile) and retry.",
            )

        logger.info("IndeedATSAdapter: SmartApply opened jk=%s url=%r", jk, page.url)
        return FormSpec(
            job_id=job_id,
            ats_type="indeed",
            board_token=jk,
            questions=[],
        )

    async def _submit_async(
        self, job: dict, filled_form: FilledForm, board_token: str
    ) -> ApplicationResult:
        jk = board_token
        job_id = job.get("id")
        viewjob_url = _VIEWJOB_BASE.format(jk=jk)

        profile = None
        if self._db is not None:
            try:
                from envoy.candidate.profile import load_profile
                profile = load_profile(self._db)
            except Exception as exc:
                logger.warning("IndeedATSAdapter: could not load profile: %s", exc)

        page = await self._browser.get_page()  # type: ignore[union-attr]

        # Auto-accept any "Leave site?" beforeunload dialogs so we can navigate freely
        page.on("dialog", lambda d: asyncio.ensure_future(d.accept()))

        await page.goto(viewjob_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
        await self._wait_for_cf(page)
        await asyncio.sleep(1.0)

        btn = page.locator('button[aria-label*="Apply" i][id]')
        try:
            await btn.first.wait_for(state="visible", timeout=8000)
        except Exception:
            pass
        if not await btn.count():
            return ApplicationResult(
                success=False,
                notes="SmartApply: Apply button not found at submit time",
                adapter="indeed",
            )
        await btn.first.click()

        sa_loaded = await self._wait_for_smartapply(page, timeout_ms=_SA_WAIT_MS)
        if not sa_loaded:
            raise ATSSessionExpiredError(
                "indeed",
                "SmartApply did not open at submit — log into za.indeed.com in Chrome",
            )

        logger.info("IndeedATSAdapter: stepping through SmartApply job_id=%s start_url=%r", job_id, page.url)

        max_steps = 15
        for step_idx in range(max_steps):
            # Wait for URL to stabilize (resolve intermediate React router redirects)
            await asyncio.sleep(0.5)
            current_url = page.url
            for _ in range(15):
                await asyncio.sleep(0.4)
                new_url = page.url
                if new_url == current_url:
                    break
                current_url = new_url
            current_url = page.url

            logger.info("IndeedATSAdapter: step=%d url=%r job_id=%s", step_idx, current_url, job_id)

            # Success check
            if any(s in current_url for s in _SUCCESS_URL_SIGNALS):
                return self._success_result(job_id, page)
            # Check title
            try:
                title = (await page.title()).lower()
                if any(s in title for s in _SUCCESS_TITLE_SIGNALS):
                    return self._success_result(job_id, page)
            except Exception:
                pass

            # Step-specific form filling
            try:
                if _STEP_LOCATION in current_url:
                    await self._handle_location_step(page, profile)
                elif _STEP_RESUME in current_url:
                    await self._handle_resume_step(page, filled_form, job_id)
                elif _SA_DOMAIN in current_url:
                    # Generic SmartApply step — LLM-answer any visible questions
                    await self._handle_qualifications_step(page, job, profile, job_id)
            except Exception as exc:
                logger.warning("IndeedATSAdapter: step handler error step=%d: %s", step_idx, exc)

            # Let React settle after any form fills, then wait for a clickable button
            await asyncio.sleep(1.0)
            _next_selector_combined = ", ".join(_NEXT_BTN_SELECTORS)
            try:
                await page.wait_for_selector(_next_selector_combined, state="visible", timeout=8000)
            except Exception:
                pass

            # Click Continue/Next/Submit and wait for navigation
            prev_url = current_url
            clicked = False
            try:
                async with page.expect_navigation(
                    timeout=_STEP_TIMEOUT, wait_until="domcontentloaded"
                ):
                    clicked = await self._click_next_on_page(page)
                    if not clicked:
                        logger.warning(
                            "IndeedATSAdapter: no Next button at step=%d url=%r job_id=%s",
                            step_idx, current_url, job_id,
                        )
                        return ApplicationResult(
                            success=False,
                            notes=f"SmartApply: no Next button at step {step_idx} url={current_url}",
                            adapter="indeed",
                        )
            except Exception:
                # Navigation timed out (validation error or slow page) — loop continues
                if not clicked:
                    return ApplicationResult(
                        success=False,
                        notes=f"SmartApply: no Next button at step {step_idx} url={current_url}",
                        adapter="indeed",
                    )

            # Wait for URL to stabilize through any redirect chain
            stable_url = page.url
            for _ in range(12):
                await asyncio.sleep(0.4)
                new_url = page.url
                if new_url == stable_url:
                    break
                stable_url = new_url

            await asyncio.sleep(0.3)

            # Success check after navigation
            if any(s in page.url for s in _SUCCESS_URL_SIGNALS):
                return self._success_result(job_id, page)

        logger.warning("IndeedATSAdapter: max steps reached without confirmation job_id=%s", job_id)
        return ApplicationResult(
            success=False,
            notes=f"SmartApply: exhausted {max_steps} steps without confirmation",
            adapter="indeed",
        )

    # ── SmartApply navigation detection ──────────────────────────────────

    async def _wait_for_smartapply(self, page, timeout_ms: int = 12_000) -> bool:
        """Return True when the page has navigated to a SmartApply form step.

        SmartApply opens as a full-page navigation after clicking Apply.
        The URL goes from za.indeed.com/viewjob → smartapply.indeed.com/applybyapplyablejobid
        → smartapply.indeed.com/beta/indeedapply/form/<step>.
        We wait for the URL to reach the form step (not just the initial redirect URL).
        If the job uses an external ATS or the user is not logged in, Indeed
        adds ?from=iaBackPress to the viewjob URL instead of navigating.
        """
        deadline = asyncio.get_event_loop().time() + timeout_ms / 1000
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(0.4)
            url = page.url
            if _SA_BACKPRESS in url:
                return False
            # Wait for the form step URL (past the initial applybyapplyablejobid redirect)
            if _SA_DOMAIN in url and "/form/" in url:
                return True
        url = page.url
        return _SA_DOMAIN in url and "/form/" in url

    # ── Step handlers ─────────────────────────────────────────────────────

    async def _handle_location_step(self, page, profile) -> None:
        """Fill missing location fields and leave pre-filled ones untouched."""
        city = profile.city if profile else None
        if city:
            await _try_fill_field(page, 'input[id*="city" i], input[placeholder*="city" i], input[name*="city" i]', city)
        # Postal code — fill from profile if available, otherwise leave blank
        postal = getattr(profile, "postal_code", None) if profile else None
        if postal:
            await _try_fill_field(page, 'input[id*="postal" i], input[placeholder*="postal" i], input[name*="postal" i]', postal)

    async def _handle_resume_step(self, page, filled_form: FilledForm, job_id) -> None:
        """Select the uploaded PDF resume if present, or upload a tailored one."""
        resume_path = filled_form.resume_path if filled_form else None

        # Check if there's an already-selected or available uploaded PDF
        pdf_card = page.locator('[data-testid*="resume"] >> text=.pdf, div:has-text(".pdf")')
        if await pdf_card.count():
            # Click the PDF card to select it (it may already be selected)
            try:
                await pdf_card.first.click(timeout=3000)
                logger.info("IndeedATSAdapter: selected uploaded PDF resume job_id=%s", job_id)
                await asyncio.sleep(0.5)
                return
            except Exception:
                pass

        # Fallback: upload via file input
        if resume_path:
            file_input = page.locator('input[type="file"]')
            if await file_input.count():
                try:
                    await file_input.first.set_input_files(resume_path)
                    logger.info("IndeedATSAdapter: uploaded resume job_id=%s path=%r", job_id, resume_path)
                    await asyncio.sleep(1.5)
                except Exception as exc:
                    logger.warning("IndeedATSAdapter: file upload failed: %s", exc)

    async def _handle_qualifications_step(self, page, job: dict, profile, job_id) -> None:
        """Answer radio buttons and text questions on a SmartApply questions step."""
        # ── Radio button groups ───────────────────────────────────────────
        try:
            radio_groups = await page.evaluate("""
            () => {
                const groups = {};
                for (const inp of document.querySelectorAll('input[type="radio"]')) {
                    if (!groups[inp.name]) {
                        // Find the question label — look for a label that is a sibling ancestor
                        let q_label = '';
                        const wrapper = inp.closest('[class*="question"], fieldset, form > div');
                        if (wrapper) {
                            const first_label = wrapper.querySelector('label, legend, h3, h4, p');
                            if (first_label) q_label = first_label.innerText.trim();
                        }
                        groups[inp.name] = {question: q_label, options: []};
                    }
                    const opt_label_el = document.querySelector('label[for="' + inp.id + '"]');
                    groups[inp.name].options.push({
                        id: inp.id, value: inp.value,
                        label: opt_label_el ? opt_label_el.innerText.trim() : inp.value,
                        checked: inp.checked
                    });
                }
                return Object.entries(groups).map(([name, g]) => ({name, ...g}));
            }
            """)
        except Exception:
            radio_groups = []

        candidate_cities = set()
        if profile and profile.city:
            for part in profile.city.replace(",", " ").split():
                candidate_cities.add(part.lower())

        for group in radio_groups:
            # Skip already-answered groups
            if any(opt["checked"] for opt in group.get("options", [])):
                continue
            q_label = (group.get("question") or "").lower()
            options = group.get("options", [])
            if not options:
                continue

            # Determine best answer value
            chosen_value = None

            # Location check: if question mentions a city the candidate is in → True
            location_match = any(city in q_label for city in candidate_cities)
            if location_match:
                chosen_value = "true"

            # Fallback: if options are true/false, pick true (optimistic default)
            if chosen_value is None:
                values = {opt["value"].lower() for opt in options}
                if values == {"true", "false"} or values == {"yes", "no"}:
                    chosen_value = "true" if "true" in values else "yes"

            if chosen_value is not None:
                for opt in options:
                    if opt["value"].lower() == chosen_value:
                        try:
                            # Use attribute selector — ID may contain colons that break CSS #id syntax
                            el = page.locator(f'input[id="{opt["id"]}"]')
                            if await el.count():
                                await el.first.click()
                                logger.debug(
                                    "IndeedATSAdapter: radio %r → %r", group.get("question", "?")[:40], chosen_value
                                )
                        except Exception as exc:
                            logger.debug("IndeedATSAdapter: radio click failed: %s", exc)
                        break

        # ── Text / textarea inputs ─────────────────────────────────────────
        try:
            text_inputs = await page.evaluate("""
            () => {
                const inputs = [...document.querySelectorAll('textarea, input[type="text"]')];
                return inputs.map(el => {
                    const label = document.querySelector('label[for="' + el.id + '"]');
                    return { id: el.id, name: el.name,
                             label: label ? label.innerText.trim() : '', existing: el.value };
                }).filter(q => q.label && !q.existing);
            }
            """)
        except Exception:
            text_inputs = []

        # Try LLM first, fall back to profile-based answers
        llm = None
        try:
            from envoy.llm.client import build_llm_client
            llm = build_llm_client()
        except Exception:
            pass

        for q_data in text_inputs:
            label_text = q_data.get("label", "")
            el_id = q_data.get("id", "")
            if not label_text or not el_id:
                continue

            answer = None

            # Profile-based fallbacks for common question types
            label_lower = label_text.lower()
            if profile:
                if any(kw in label_lower for kw in ("salary", "rate", "compensation", "pay", "ctc", "remuneration")):
                    if profile.salary_floor and profile.salary_floor > 0:
                        answer = str(int(profile.salary_floor))
                    else:
                        answer = "Market related"
                elif any(kw in label_lower for kw in ("notice", "available", "start date")):
                    answer = getattr(profile, "notice_period", None) or "1 month"
                elif any(kw in label_lower for kw in ("address", "location", "city", "where do you live")):
                    city = getattr(profile, "city", None) or ""
                    country = getattr(profile, "country", None) or "South Africa"
                    answer = f"{city}, {country}" if city else country
                elif any(kw in label_lower for kw in ("year", "experience")):
                    yoe = getattr(profile, "years_of_experience", None)
                    answer = str(int(yoe)) if yoe else "4"

            # LLM fallback
            if answer is None and llm is not None and profile is not None:
                try:
                    from envoy.llm.answer import generate_answer
                    from envoy.ats.schemas import FormQuestion
                    fq = FormQuestion(
                        name=q_data.get("name") or el_id,
                        label=label_text,
                        field_type="textarea",
                        required=False,
                        options=[],
                    )
                    answer = generate_answer(fq, job, profile, llm)
                except Exception as exc:
                    logger.debug("IndeedATSAdapter: LLM answer failed for %r: %s", label_text[:40], exc)

            if answer:
                try:
                    el = page.locator(f'input[id="{el_id}"], textarea[id="{el_id}"]')
                    if await el.count():
                        await _react_fill(page, el.first, str(answer))
                except Exception as exc:
                    logger.debug("IndeedATSAdapter: fill failed for %r: %s", label_text[:40], exc)

    # ── Helpers ───────────────────────────────────────────────────────────

    def _success_result(self, job_id, page) -> ApplicationResult:
        logger.info("IndeedATSAdapter: submitted job_id=%s final_url=%r", job_id, page.url)
        return ApplicationResult(success=True, adapter="indeed")

    async def _click_next_on_page(self, page) -> bool:
        for sel in _NEXT_BTN_SELECTORS:
            try:
                btn = page.locator(sel)
                count = await btn.count()
                if count == 0:
                    continue
                # Find the first visible, enabled button matching this selector
                for i in range(min(count, 5)):
                    el = btn.nth(i)
                    try:
                        vis = await el.is_visible()
                        ena = await el.is_enabled()
                        if vis and ena:
                            logger.debug("IndeedATSAdapter: clicking sel=%r i=%d", sel, i)
                            await el.click(timeout=8000)
                            return True
                        logger.debug("IndeedATSAdapter: skip sel=%r i=%d vis=%s ena=%s", sel, i, vis, ena)
                    except Exception as exc:
                        # Navigation triggered by click destroys the execution context —
                        # treat this as a successful click.
                        exc_str = str(exc).lower()
                        logger.debug("IndeedATSAdapter: click exc sel=%r i=%d: %s", sel, i, exc_str[:80])
                        if "execution context" in exc_str or "navigation" in exc_str or "detached" in exc_str:
                            return True
            except Exception as exc:
                logger.debug("IndeedATSAdapter: selector exc %r: %s", sel, exc)
        return False

    async def _wait_for_cf(self, page) -> None:
        deadline = asyncio.get_event_loop().time() + _CF_WAIT_TIMEOUT
        _interactive_attempted = False
        while asyncio.get_event_loop().time() < deadline:
            try:
                title = (await asyncio.wait_for(page.title(), timeout=5.0)).lower()
            except asyncio.TimeoutError:
                raise ATSBlockedError("Indeed: page.title() timed out — Chrome may be frozen")
            except Exception as exc:
                if "execution context" in str(exc).lower():
                    await asyncio.sleep(1.0)
                    continue
                raise
            if any(t in title for t in _CF_TITLES):
                elapsed = _CF_WAIT_TIMEOUT - (deadline - asyncio.get_event_loop().time())
                if not _interactive_attempted and elapsed >= 5.0:
                    _interactive_attempted = True
                    clicked = False
                    for sel in _CF_BUTTON_SELECTORS:
                        try:
                            el = page.locator(sel)
                            if await el.count() > 0:
                                await el.first.click(timeout=3000)
                                clicked = True
                                await asyncio.sleep(3.0)
                                break
                        except Exception:
                            pass
                    if not clicked:
                        try:
                            from envoy.captcha.solver import CaptchaSolver
                            await CaptchaSolver().solve_cloudflare_turnstile(page)
                            await asyncio.sleep(3.0)
                        except Exception as exc:
                            logger.debug("IndeedATSAdapter: Turnstile solver error: %s", exc)
                await asyncio.sleep(1.0)
                continue
            if "blocked" in title or "access denied" in title:
                raise ATSBlockedError(f"Indeed blocked this session: {page.url}")
            return
        try:
            title = (await asyncio.wait_for(page.title(), timeout=5.0)).lower()
        except Exception:
            return
        if any(t in title for t in _CF_TITLES):
            raise ATSBlockedError("Indeed Cloudflare challenge did not resolve in time")


# ── Module-level helpers ──────────────────────────────────────────────────────

async def _try_fill_field(page, selector: str, value: str) -> None:
    """Fill the first matching visible input, if found."""
    try:
        el = page.locator(selector)
        if await el.count():
            await _react_fill(page, el.first, value)
    except Exception:
        pass


async def _react_fill(page_or_frame, locator, value: str) -> None:
    """Fill and dispatch React synthetic events so controlled inputs register the value."""
    try:
        await locator.click()
        await locator.fill(value)
        await locator.evaluate(
            """(el, v) => {
                const nativeSetter =
                    Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value')?.set
                    || Object.getOwnPropertyDescriptor(window.HTMLTextAreaElement.prototype, 'value')?.set;
                if (nativeSetter) nativeSetter.call(el, v);
                el.dispatchEvent(new Event('input',  { bubbles: true }));
                el.dispatchEvent(new Event('change', { bubbles: true }));
            }""",
            value,
        )
    except Exception as exc:
        logger.debug("IndeedATSAdapter._react_fill failed: %s", exc)
