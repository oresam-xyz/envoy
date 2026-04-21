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

# Init script injected before any page JS to intercept grecaptcha.enterprise.execute.
# SmartApply calls execute() on React component mount — injecting the mock at that
# point (rather than after page load) ensures the returned Promise resolves with our
# 2captcha token before React sets captchaToken state, unblocking the Continue button.
_RECAPTCHA_INTERCEPT_SCRIPT = """
(function() {
    if (window._reCaptchaInterceptInstalled) return;
    window._reCaptchaInterceptInstalled = true;
    window._captchaResolvers = [];
    window._solvedCaptchaToken = null;
    window._captchaSitekey = null;
    window._captchaAction = null;

    window._resolveRecaptcha = function(token) {
        window._solvedCaptchaToken = token;
        var rs = window._captchaResolvers.splice(0);
        for (var i = 0; i < rs.length; i++) { rs[i](token); }
    };

    function patchEnterprise() {
        var ge = window.grecaptcha && window.grecaptcha.enterprise;
        if (!ge || ge._mocked) return false;
        ge.execute = function(sitekey, opts) {
            window._captchaSitekey = sitekey;
            window._captchaAction = opts && opts.action;
            if (window._solvedCaptchaToken) {
                return Promise.resolve(window._solvedCaptchaToken);
            }
            return new Promise(function(resolve) {
                window._captchaResolvers.push(resolve);
            });
        };
        ge._mocked = true;
        return true;
    }

    function poll(n) {
        if (n <= 0) return;
        if (!patchEnterprise()) { setTimeout(function() { poll(n - 1); }, 100); }
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', function() { poll(80); });
    } else {
        poll(80);
    }
})();
"""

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
        self._init_script_added = False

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
        """Extract the jk from the apply_url — no browser interaction needed.

        SmartApply requires clicking Apply from viewjob to establish a session token
        (iaToken), so we defer all browser work to submit().  get_form() is purely
        a jk extraction step; the board_token is just the jk value.
        """
        apply_url = job.get("apply_url", "")
        job_id = int(job.get("id", 0))

        parsed = urlparse(apply_url)
        jk = parse_qs(parsed.query).get("jk", [None])[0]
        if not jk:
            logger.warning("IndeedATSAdapter: could not extract jk from apply_url=%r", apply_url)
            return FormSpec(job_id=job_id, ats_type="indeed", board_token=None, questions=[])

        logger.info("IndeedATSAdapter: get_form jk=%s job_id=%s", jk, job_id)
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

        def _dialog_handler(d):
            asyncio.ensure_future(d.accept())
        try:
            page.remove_listener("dialog", _dialog_handler)
        except Exception:
            pass
        page.on("dialog", _dialog_handler)

        # Install the reCAPTCHA intercept init script once per submit call.
        # It runs before any page JS on every navigation so the mock is in place
        # before SmartApply's React components mount and call execute().
        if not self._init_script_added:
            try:
                await page.add_init_script(script=_RECAPTCHA_INTERCEPT_SCRIPT)
                self._init_script_added = True
            except Exception as exc:
                logger.warning("IndeedATSAdapter: add_init_script failed: %s", exc)

        # Clear any stale SmartApply/beforeunload state by navigating to a neutral page
        # first.  SmartApply registers a beforeunload handler that aborts direct viewjob
        # navigation if the page is left on SmartApply between calls.
        try:
            await page.goto("about:blank", timeout=5_000, wait_until="load")
        except Exception:
            pass
        await asyncio.sleep(0.5)

        # Navigate to viewjob and click Apply.
        # Use dispatch_event("click") so we can trigger even a temporarily-disabled
        # Apply button (Indeed disables the button briefly after previous attempts).
        await page.goto(viewjob_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
        await self._wait_for_cf(page)
        await asyncio.sleep(1.5)

        # Broad selector — try labelled buttons first, fall back to text-based.
        # The [id] constraint was too strict; some viewjob pages omit it.
        btn = page.locator(
            'button[aria-label*="Apply" i], '
            'button[aria-label*="Continue applying" i], '
            'a[aria-label*="Apply" i], '
            '[data-testid*="apply-button" i], '
            'button:has-text("Apply now"), '
            'button:has-text("Apply")'
        )
        try:
            await btn.first.wait_for(state="visible", timeout=10_000)
        except Exception:
            pass
        if not await btn.count():
            try:
                title = await page.title()
                url_now = page.url
            except Exception:
                title, url_now = "?", "?"
            logger.warning(
                "IndeedATSAdapter: Apply button not found job_id=%s url=%r title=%r",
                job_id, url_now, title,
            )
            return ApplicationResult(
                success=False,
                notes=f"SmartApply: Apply button not found (url={url_now!r})",
                adapter="indeed",
            )

        # Listen for a new popup/tab that SmartApply may open instead of doing a
        # full-page navigation.  Register before clicking so we don't miss a fast popup.
        _new_page_fut: asyncio.Future = asyncio.get_event_loop().create_future()
        def _on_new_page(new_p):
            if not _new_page_fut.done():
                _new_page_fut.set_result(new_p)
        try:
            page.context.on("page", _on_new_page)
        except Exception:
            pass

        # Use a real Playwright click (generates isTrusted=true mouse events).
        # SmartApply's click handler checks isTrusted and rejects synthetic events.
        try:
            await btn.first.click(timeout=15_000)
        except Exception as exc:
            exc_str = str(exc).lower()
            # Navigation triggered by click destroys the execution context — treat as success
            if "execution context" in exc_str or "navigation" in exc_str or "detached" in exc_str:
                pass  # click worked, page is navigating
            else:
                logger.warning("IndeedATSAdapter: Apply button click failed: %s", exc)
                try:
                    page.context.remove_listener("page", _on_new_page)
                except Exception:
                    pass
                return ApplicationResult(
                    success=False,
                    notes=f"SmartApply: Apply button click failed: {exc}",
                    adapter="indeed",
                )

        # SmartApply may open as either:
        #   (a) full-page navigation in the current tab, or
        #   (b) a popup / new tab
        # Check both simultaneously within _SA_WAIT_MS.
        sa_page = await self._wait_for_smartapply_any(
            page, _new_page_fut, timeout_ms=_SA_WAIT_MS
        )
        try:
            page.context.remove_listener("page", _on_new_page)
        except Exception:
            pass

        if sa_page is None:
            cur_url = page.url
            if "secure.indeed.com" in cur_url or "login" in cur_url:
                raise ATSSessionExpiredError(
                    "indeed",
                    "SmartApply redirected to login — log into za.indeed.com in Chrome",
                )
            return ApplicationResult(
                success=False,
                notes=f"SmartApply did not open (url={cur_url!r})",
                adapter="indeed",
            )

        # If SmartApply opened in a popup, install the reCAPTCHA intercept there too.
        if sa_page is not page:
            page = sa_page
            try:
                await page.add_init_script(script=_RECAPTCHA_INTERCEPT_SCRIPT)
            except Exception:
                pass

        logger.info("IndeedATSAdapter: stepping through SmartApply job_id=%s start_url=%r", job_id, page.url)

        max_steps = 40
        for step_idx in range(max_steps):
            # Wait for URL to stabilize (resolve intermediate React router redirects)
            await asyncio.sleep(0.5)
            current_url = page.url
            for _ in range(10):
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

            # If the page has navigated completely away from SmartApply and it's not
            # the viewjob backpress redirect, SmartApply likely completed successfully
            # and closed/redirected its page (common post-apply behaviour).
            if _SA_DOMAIN not in current_url and "za.indeed.com" not in current_url:
                if _SA_BACKPRESS in current_url:
                    return ApplicationResult(
                        success=False,
                        notes="SmartApply dismissed (iaBackPress — external ATS or not logged in)",
                        adapter="indeed",
                    )
                if step_idx > 0:
                    logger.info(
                        "IndeedATSAdapter: page left SmartApply domain step=%d url=%r — treating as success",
                        step_idx, current_url,
                    )
                    return self._success_result(job_id, page)

            # SmartApply questions use React client-side routing — the URL stays at
            # questions/1 between sub-pages, so expect_navigation never fires. We detect
            # whether we're in a questions sub-step and skip the navigation wait for those.
            is_questions_step = "questions-module" in current_url

            # Step-specific form filling
            try:
                if _STEP_LOCATION in current_url:
                    await self._handle_location_step(page, profile)
                elif _STEP_RESUME in current_url:
                    await self._handle_resume_step(page, filled_form, job_id)
                elif _SA_DOMAIN in current_url:
                    # Generic SmartApply step — answer any visible questions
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

            prev_url = current_url

            if is_questions_step:
                # Questions use client-side routing — just click and wait briefly.
                # expect_navigation would timeout on every sub-page transition (15s × N pages).

                # Capture XHR/fetch requests made during the Continue click so we can diagnose
                # whether the form is blocked client-side or server-side.
                _requests_seen: list[str] = []
                _responses_seen: list[tuple[str, int]] = []
                def _on_req(req):
                    if req.resource_type in ("xhr", "fetch"):
                        _requests_seen.append(req.url[:100])
                def _on_resp(resp):
                    if resp.request.resource_type in ("xhr", "fetch"):
                        _responses_seen.append((resp.url[:80], resp.status))
                page.on("request", _on_req)
                page.on("response", _on_resp)

                clicked = await self._click_next_on_page(page)

                page.remove_listener("request", _on_req)
                page.remove_listener("response", _on_resp)

                if not clicked:
                    logger.warning(
                        "IndeedATSAdapter: no Next button at questions step=%d url=%r job_id=%s",
                        step_idx, current_url, job_id,
                    )
                    return ApplicationResult(
                        success=False,
                        notes=f"SmartApply: no Next button at step {step_idx} url={current_url}",
                        adapter="indeed",
                    )

                await asyncio.sleep(2.5)

                if _requests_seen or _responses_seen:
                    logger.info(
                        "IndeedATSAdapter: XHR after Continue step=%d reqs=%r resp=%r",
                        step_idx, _requests_seen, _responses_seen,
                    )
            else:
                # Full-page navigation expected (location, resume, review, etc.)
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
                    if not clicked:
                        return ApplicationResult(
                            success=False,
                            notes=f"SmartApply: no Next button at step {step_idx} url={current_url}",
                            adapter="indeed",
                        )

            # Wait for URL to stabilize through any redirect chain
            stable_url = page.url
            for _ in range(10):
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

    async def _wait_for_smartapply_any(
        self, page, new_page_fut: "asyncio.Future", timeout_ms: int = 12_000
    ):
        """Wait for SmartApply to open in either the current tab or a new popup.

        Returns the Page that contains SmartApply, or None if it didn't open.
        SmartApply may open as:
          (a) full-page navigation in the current tab (URL → smartapply.indeed.com/form/…)
          (b) a popup / new tab (common on many Indeed job pages)
        """
        def _is_sa(url: str) -> bool:
            return _SA_DOMAIN in url and "/form/" in url

        deadline = asyncio.get_event_loop().time() + timeout_ms / 1000
        while asyncio.get_event_loop().time() < deadline:
            await asyncio.sleep(0.4)
            # (a) current tab navigated to SmartApply
            cur_url = page.url
            if _SA_BACKPRESS in cur_url:
                return None
            if _is_sa(cur_url):
                return page
            # (b) new popup/tab opened
            if new_page_fut.done():
                new_p = new_page_fut.result()
                # Wait briefly for the new page to navigate to SmartApply
                for _ in range(20):
                    await asyncio.sleep(0.4)
                    try:
                        np_url = new_p.url
                    except Exception:
                        break
                    if _is_sa(np_url):
                        logger.info(
                            "IndeedATSAdapter: SmartApply opened in popup url=%r", np_url
                        )
                        return new_p
                    if _SA_BACKPRESS in np_url:
                        return None
        # Final check
        if _is_sa(page.url):
            return page
        return None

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
        """Answer radio buttons, dropdowns, and text questions on a SmartApply questions step."""
        # ── Radio button groups ───────────────────────────────────────────
        try:
            radio_groups = await page.evaluate("""
            () => {
                const groups = {};
                for (const inp of document.querySelectorAll('input[type="radio"]')) {
                    if (!groups[inp.name]) {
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

        logger.info(
            "IndeedATSAdapter: qualifications step job_id=%s radio_groups=%d labels=%r",
            job_id, len(radio_groups),
            [(g.get("question") or "?")[:40] for g in radio_groups],
        )

        candidate_cities = set()
        if profile and profile.city:
            for part in profile.city.replace(",", " ").split():
                candidate_cities.add(part.lower())

        skipped = 0
        answered = 0
        for group in radio_groups:
            # Skip already-answered groups
            if any(opt["checked"] for opt in group.get("options", [])):
                skipped += 1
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

            # Year/experience range options (e.g. "3 to 5 Years", "5 Years and more")
            if chosen_value is None:
                import re as _re
                year_opts = []
                for opt in options:
                    t = opt.get("label", opt.get("value", "")).lower()
                    if "year" in t or "yr" in t:
                        nums = list(map(int, _re.findall(r"\d+", t)))
                        year_opts.append((opt, nums))
                if year_opts:
                    yoe = getattr(profile, "years_of_experience", None) if profile else None
                    yoe_int = int(yoe) if yoe else 4
                    for opt, nums in year_opts:
                        if len(nums) == 1 and yoe_int >= nums[0]:
                            chosen_value = opt["value"].lower()
                            break
                        elif len(nums) >= 2 and nums[0] <= yoe_int <= nums[1]:
                            chosen_value = opt["value"].lower()
                            break
                    if chosen_value is None:
                        chosen_value = year_opts[-1][0]["value"].lower()

            # Last resort: pick first option — blank required radio blocks the whole form
            if chosen_value is None and options:
                chosen_value = options[0]["value"].lower()
                logger.debug(
                    "IndeedATSAdapter: radio last-resort first-option for group %r → %r",
                    group.get("question", "")[:40], chosen_value,
                )

            if chosen_value is not None:
                for opt in options:
                    if opt["value"].lower() == chosen_value:
                        try:
                            # Use attribute selector — ID may contain colons that break CSS #id syntax
                            el = page.locator(f'input[id="{opt["id"]}"]')
                            if await el.count():
                                await el.first.click()
                                answered += 1
                                logger.info(
                                    "IndeedATSAdapter: radio answered %r → %r job_id=%s",
                                    group.get("question", "?")[:40], chosen_value, job_id,
                                )
                        except Exception as exc:
                            logger.debug("IndeedATSAdapter: radio click failed: %s", exc)
                        break

        logger.info(
            "IndeedATSAdapter: radio summary job_id=%s skipped=%d answered=%d",
            job_id, skipped, answered,
        )

        # ── Dropdown / select inputs ──────────────────────────────────────
        try:
            select_elements = await page.evaluate("""
            () => {
                return [...document.querySelectorAll('select')].map(el => {
                    const label = document.querySelector('label[for="' + el.id + '"]');
                    return {
                        id: el.id, name: el.name,
                        label: label ? label.innerText.trim() : '',
                        options: [...el.options].map(o => ({value: o.value, text: o.text.trim()})),
                        current: el.value
                    };
                }).filter(q => q.label);
            }
            """)
        except Exception:
            select_elements = []

        for sel_data in select_elements:
            label_text = sel_data.get("label", "")
            el_id = sel_data.get("id", "")
            current_val = sel_data.get("current", "")
            options = sel_data.get("options", [])
            if not label_text or not el_id or not options:
                continue
            # Skip if already answered (not blank/placeholder)
            non_empty = [o for o in options if o.get("value", "").strip()]
            if current_val and current_val in [o["value"] for o in non_empty]:
                continue

            label_lower = label_text.lower()
            chosen_value = None
            option_values = [o["value"].lower() for o in non_empty]
            option_texts = [o["text"].lower() for o in non_empty]

            # Prefer "yes" for authorisation/willingness questions
            if any(kw in label_lower for kw in ("authorized", "authorised", "eligible", "right to work", "legally")):
                for o in non_empty:
                    if o["text"].lower() in ("yes", "true", "1"):
                        chosen_value = o["value"]
                        break

            # Notice period
            if chosen_value is None and any(kw in label_lower for kw in ("notice", "available")):
                notice = getattr(profile, "notice_period", None) if profile else None
                if notice:
                    notice_l = notice.lower()
                    for o in non_empty:
                        if any(part in o["text"].lower() for part in notice_l.split()):
                            chosen_value = o["value"]
                            break

            # Experience level
            if chosen_value is None and any(kw in label_lower for kw in ("experience", "year")):
                yoe = getattr(profile, "years_of_experience", None) if profile else None
                if yoe is not None:
                    yoe_int = int(yoe)
                    # Try to pick the option that fits the year range
                    for o in non_empty:
                        t = o["text"]
                        # Match "4", "4+", "3-5", etc.
                        import re as _re
                        nums = list(map(int, _re.findall(r"\d+", t)))
                        if not nums:
                            continue
                        if len(nums) == 1:
                            if yoe_int >= nums[0]:
                                chosen_value = o["value"]
                                break
                        elif len(nums) >= 2:
                            if nums[0] <= yoe_int <= nums[1]:
                                chosen_value = o["value"]
                                break

            # Fallback: pick first non-empty option for required questions
            if chosen_value is None and non_empty:
                # Prefer "yes" / "true" options
                for o in non_empty:
                    if o["text"].lower() in ("yes", "true"):
                        chosen_value = o["value"]
                        break
                if chosen_value is None:
                    chosen_value = non_empty[0]["value"]

            if chosen_value is not None:
                try:
                    el = page.locator(f'select[id="{el_id}"]')
                    if await el.count():
                        await el.first.select_option(chosen_value)
                        logger.info(
                            "IndeedATSAdapter: select %r → %r job_id=%s",
                            label_text[:40], chosen_value, job_id,
                        )
                except Exception as exc:
                    logger.debug("IndeedATSAdapter: select failed for %r: %s", label_text[:40], exc)

        # ── Text / textarea inputs ─────────────────────────────────────────
        try:
            text_inputs = await page.evaluate("""
            () => {
                const inputs = [...document.querySelectorAll('textarea, input[type="text"]')];
                return inputs.map(el => {
                    const label = document.querySelector('label[for="' + el.id + '"]');
                    return { id: el.id, name: el.name, required: el.required,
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

        logger.info(
            "IndeedATSAdapter: qualifications step job_id=%s selects=%d text_inputs=%d",
            job_id, len(select_elements), len(text_inputs),
        )
        if text_inputs:
            logger.info(
                "IndeedATSAdapter: text question labels job_id=%s labels=%r",
                job_id,
                [q.get("label", "")[:50] for q in text_inputs],
            )

        for q_data in text_inputs:
            label_text = q_data.get("label", "")
            el_id = q_data.get("id", "")
            if not label_text or not el_id:
                continue

            answer = None

            # Profile-based fallbacks for common question types
            # NOTE: use word-boundary regex for short keywords that are substrings of
            # unrelated words (e.g. "rate" in "elaborate", "pay" in "payment").
            import re as _re_kw
            label_lower = label_text.lower()
            def _kw(word: str) -> bool:
                return bool(_re_kw.search(r"\b" + _re_kw.escape(word) + r"\b", label_lower))

            if profile:
                if any(_kw(kw) for kw in ("salary", "rate", "compensation", "pay", "ctc", "remuneration")):
                    if profile.salary_floor and profile.salary_floor > 0:
                        answer = str(int(profile.salary_floor))
                    else:
                        answer = "Market related"
                elif any(_kw(kw) for kw in ("notice", "available", "start date")):
                    answer = getattr(profile, "notice_period", None) or "1 month"
                elif any(_kw(kw) for kw in ("address", "location", "city", "where do you live")):
                    city = getattr(profile, "city", None) or ""
                    country = getattr(profile, "country", None) or "South Africa"
                    answer = f"{city}, {country}" if city else country
                elif any(_kw(kw) for kw in ("year", "experience")):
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

            # Required-field fallback: if still no answer and field is required, provide
            # a generic affirmative so the form can advance (LLM will give better answers
            # when enabled; this prevents the form from being permanently blocked).
            if answer is None and q_data.get("required"):
                label_lower = label_text.lower()
                if any(label_lower.startswith(kw) for kw in ("do you", "have you", "are you", "can you", "will you")):
                    answer = "Yes"
                elif any(kw in label_lower for kw in ("describe", "explain", "tell us", "why", "what")):
                    answer = "I have relevant professional experience and am well-suited for this role."
                else:
                    answer = "Yes, I meet this requirement."
                logger.info(
                    "IndeedATSAdapter: required text fallback for %r → %r job_id=%s",
                    label_text[:40], answer, job_id,
                )

            if answer:
                try:
                    el = page.locator(f'input[id="{el_id}"], textarea[id="{el_id}"]')
                    if await el.count():
                        await _react_fill(page, el.first, str(answer))
                except Exception as exc:
                    logger.debug("IndeedATSAdapter: fill failed for %r: %s", label_text[:40], exc)

        # Diagnostic: log all textarea/text values and any visible error messages
        try:
            diag = await page.evaluate("""
            () => {
                const fields = [...document.querySelectorAll('textarea, input[type="text"]')]
                    .map(el => {
                        const lbl = document.querySelector('label[for="' + el.id + '"]');
                        return {label: lbl ? lbl.innerText.trim().slice(0, 30) : el.name, value: el.value, required: el.required};
                    });
                const errors = [...document.querySelectorAll('[class*="error" i], [role="alert"]')]
                    .map(el => el.innerText.trim()).filter(t => t.length > 0 && t.length < 200);
                return {fields, errors};
            }
            """)
            logger.info("IndeedATSAdapter: diag job_id=%s fields=%r errors=%r", job_id, diag.get("fields", []), diag.get("errors", []))
        except Exception as exc:
            logger.debug("IndeedATSAdapter: diag failed: %s", exc)

        # Solve reCAPTCHA if present — required before Continue will advance the form
        await self._solve_recaptcha_on_page(page, job_id)

    # ── Helpers ───────────────────────────────────────────────────────────

    def _success_result(self, job_id, page) -> ApplicationResult:
        logger.info("IndeedATSAdapter: submitted job_id=%s final_url=%r", job_id, page.url)
        return ApplicationResult(success=True, adapter="indeed")

    async def _solve_recaptcha_on_page(self, page, job_id) -> None:
        """Solve reCAPTCHA Enterprise and resolve the pending Promise so React can advance.

        The init script (_RECAPTCHA_INTERCEPT_SCRIPT) intercepts execute() before React
        calls it on mount, returning a pending Promise.  This method detects when
        _captchaSitekey is populated (the interceptor fired), solves with 2captcha,
        then calls _resolveRecaptcha(token) to fulfil the Promise and let React update
        captchaToken state — after which Continue becomes functional.
        """
        try:
            # Phase 1: wait for the interceptor to capture the sitekey (up to 6s)
            sitekey = None
            for _ in range(30):
                try:
                    val = await page.evaluate("() => window._captchaSitekey || null")
                    if val:
                        sitekey = val
                        break
                except Exception:
                    pass
                await asyncio.sleep(0.2)

            # Diagnostics regardless of whether interceptor fired
            try:
                diag_js = await page.evaluate("""
                    () => {
                        const gc = window.grecaptcha || {};
                        return {
                            keys: Object.keys(gc).filter(k => k !== '_mocked'),
                            enterprise_keys: gc.enterprise ? Object.keys(gc.enterprise).filter(k => k !== '_mocked') : [],
                            intercepted: !!window._reCaptchaInterceptInstalled,
                            captchaSitekey: window._captchaSitekey || null,
                            pendingResolvers: (window._captchaResolvers || []).length,
                            alreadySolved: !!window._solvedCaptchaToken,
                        };
                    }
                """)
                logger.info("IndeedATSAdapter: grecaptcha diag job_id=%s %r", job_id, diag_js)
            except Exception:
                pass

            if not sitekey:
                # Interceptor didn't fire — reCAPTCHA may not be on this sub-step
                logger.info("IndeedATSAdapter: no reCAPTCHA sitekey captured job_id=%s", job_id)
                return

            # Check if already solved (token set from a previous sub-step)
            already = await page.evaluate("() => !!window._solvedCaptchaToken")
            if already:
                logger.info(
                    "IndeedATSAdapter: reCAPTCHA already solved job_id=%s — skipping 2captcha call",
                    job_id,
                )
                # Still call _resolveRecaptcha in case there are fresh pending resolvers
                await page.evaluate("""
                    () => {
                        if (window._solvedCaptchaToken && window._captchaResolvers.length) {
                            window._resolveRecaptcha(window._solvedCaptchaToken);
                        }
                    }
                """)
                return

            # Phase 2: solve via 2captcha
            logger.info(
                "IndeedATSAdapter: reCAPTCHA Enterprise sitekey=%.20s job_id=%s — solving",
                sitekey, job_id,
            )
            from envoy.captcha.solver import CaptchaSolver
            solver = CaptchaSolver()
            loop = asyncio.get_event_loop()
            token = await loop.run_in_executor(
                None, lambda: solver.solve_recaptcha_v2(page.url, sitekey, is_invisible=True)
            )

            # Phase 3: resolve the pending Promise so React's .then(tok => setState) fires
            await page.evaluate("(tok) => window._resolveRecaptcha(tok)", token)
            logger.info(
                "IndeedATSAdapter: reCAPTCHA resolved job_id=%s token=%.12s…", job_id, token
            )

            # Give React time to process the resolved Promise and re-render
            await asyncio.sleep(1.5)

        except Exception as exc:
            logger.warning(
                "IndeedATSAdapter: reCAPTCHA solve failed: %s — continuing anyway", exc
            )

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
                            logger.info("IndeedATSAdapter: clicking Continue sel=%r i=%d", sel, i)
                            await el.click(timeout=8000)
                            return True
                        logger.info("IndeedATSAdapter: skip btn sel=%r i=%d vis=%s ena=%s", sel, i, vis, ena)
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
