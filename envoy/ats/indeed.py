"""
Indeed ATS adapter — Phase Indeed.

Playwright-driven application submission via smartapply.indeed.com.
Handles all standard form steps, the intervention (disqualification) page,
reason-for-applying generation, reCAPTCHA v2, and OTP interception.

Prerequisites:
  - Chrome running with --remote-debugging-port=9222 --user-data-dir=~/.envoy/chrome-profile
  - Logged into Indeed in that Chrome profile
  - Gmail credentials in CredentialsStore (for OTP interception)
  - Ollama running with gemma3:4b pulled (for CAPTCHA solving)
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import time
from typing import TYPE_CHECKING

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import (
    ApplicationResult,
    FilledAnswer,
    FilledForm,
    FormQuestion,
    FormSpec,
    QuestionOption,
)

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager
    from envoy.captcha.solver import CaptchaSolver
    from envoy.email.gmail_client import GmailClient
    from envoy.llm.client import LLMClient

logger = logging.getLogger("envoy.ats.indeed")

_SMARTAPPLY_HOST = "smartapply.indeed.com"
_POST_APPLY_PATH = "/post-apply"
_OTP_QUERY = "from:login@indeed.com subject:code newer_than:5m"
_OTP_REGEX = re.compile(r"\b(\d{6})\b")


class IndeedATSAdapter(ATSAdapter):
    """Playwright-driven Indeed application adapter.

    Args:
        browser:  BrowserManager instance (shared across invocations)
        captcha:  CaptchaSolver instance
        gmail:    Optional GmailClient for OTP interception
        llm:      Optional LLMClient for "reason for applying" generation
    """

    def __init__(
        self,
        browser: "BrowserManager",
        captcha: "CaptchaSolver",
        gmail: "GmailClient | None" = None,
        llm: "LLMClient | None" = None,
    ) -> None:
        self._browser = browser
        self._captcha = captcha
        self._gmail = gmail
        self._llm = llm

    # ------------------------------------------------------------------
    # ATSAdapter interface
    # ------------------------------------------------------------------

    def detect(self, apply_url: str) -> bool:
        """Return True for Indeed job and apply URLs."""
        return "indeed.com" in apply_url.lower()

    def get_form(self, job: dict) -> FormSpec:
        """Navigate the Indeed apply flow and collect all screening questions."""
        return asyncio.run(self._async_get_form(job))

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Fill and submit an Indeed application."""
        return asyncio.run(self._async_submit(job, filled_form))

    # ------------------------------------------------------------------
    # Human-like pacing + post-navigation checks
    # ------------------------------------------------------------------

    @staticmethod
    async def _human_delay(min_ms: int = 800, max_ms: int = 2500) -> None:
        """Sleep for a random human-like interval to avoid bot detection."""
        await asyncio.sleep(random.uniform(min_ms / 1000, max_ms / 1000))

    async def _wait_for_cf_challenge(self, page, timeout: float = 20.0) -> None:
        """Wait for a Cloudflare JS auto-challenge to resolve.

        CF's JS challenge fires domcontentloaded early while the verification
        runs. Title is "Just a moment..." or similar. We poll until the title
        changes to something real, then give it a extra second to fully render.
        """
        cf_titles = {"just a moment", "checking your browser", "attention required"}
        deadline = asyncio.get_event_loop().time() + timeout
        while asyncio.get_event_loop().time() < deadline:
            try:
                title = (await page.title()).lower()
            except Exception:
                break
            if not any(t in title for t in cf_titles):
                break
            logger.debug("CF challenge active (title=%r), waiting...", title)
            await asyncio.sleep(1)
        else:
            logger.warning("CF challenge did not resolve within %.0fs", timeout)
            return
        await asyncio.sleep(1)  # let React finish rendering after CF redirect

    async def _after_navigate(self, page, scroll: bool = True) -> None:
        """Run after every navigation — wait for CF, humanize, solve Turnstile."""
        from envoy.captcha.solver import CaptchaSolverError
        await self._wait_for_cf_challenge(page)
        await self._browser.humanize(page, scroll=scroll)
        try:
            await self._captcha.solve_cloudflare_turnstile(page)
        except CaptchaSolverError as exc:
            logger.warning("Cloudflare Turnstile solve failed: %s", exc)

    # ------------------------------------------------------------------
    # Async implementation — get_form
    # ------------------------------------------------------------------

    async def _async_get_form(self, job: dict) -> FormSpec:
        apply_url = job["apply_url"]
        job_id = job["id"]

        page = await self._browser.get_page()

        async def _accept_dialog(d):
            try:
                await d.accept()
            except Exception:
                pass
        page.on("dialog", lambda d: asyncio.create_task(_accept_dialog(d)))

        try:
            await self._human_delay(500, 1500)
            await page.goto(apply_url, wait_until="domcontentloaded", timeout=30000)
            title = await page.title()
            logger.debug("get_form: page title=%r  url=%s", title, page.url)
            await self._after_navigate(page)
            await self._human_delay()
            await self._wait_for_smartapply(page)

            questions: list[FormQuestion] = []
            visited_pages: set[str] = set()

            # Walk through the form until we leave the questions section
            while True:
                url = page.url
                if "questions-module/questions" not in url:
                    # Advance to the questions section
                    advanced = await self._advance_to_questions(page, url)
                    if not advanced:
                        break
                    url = page.url

                if url in visited_pages:
                    break
                visited_pages.add(url)

                # Wait for React to render question inputs before scraping
                try:
                    await page.wait_for_selector('input[name^="q_"]', timeout=8000)
                except Exception:
                    pass  # Page may have no q_ inputs (e.g. textarea-only page)

                page_questions = await self._scrape_question_page(page)
                questions.extend(page_questions)

                # Try to navigate to next question page
                has_next = await self._click_next(page)
                if not has_next:
                    break
                await page.wait_for_load_state("domcontentloaded", timeout=10000)
                await self._human_delay(500, 1200)

            return FormSpec(
                job_id=job_id,
                ats_type="indeed",
                board_token=None,
                questions=questions,
            )
        finally:
            await page.close()

    async def _wait_for_smartapply(self, page) -> None:
        """Navigate to the smartapply apply flow.

        Preferred path: extract the smartapply URL from the Apply button's
        data attributes and navigate there directly — avoids the click-redirect
        cycle that can trigger Cloudflare bot detection.

        Fallback: click the button and wait for the redirect.
        """
        if _SMARTAPPLY_HOST in page.url:
            return

        if "indeed.com" not in page.url:
            return

        # --- Strategy 1: extract URL from button data attributes ---
        smartapply_url = await self._extract_smartapply_url(page)
        logger.debug("_extract_smartapply_url returned: %s", smartapply_url)
        if smartapply_url:
            logger.debug("Navigating directly to smartapply URL: %s", smartapply_url[:80])
            await page.goto(smartapply_url, wait_until="domcontentloaded", timeout=30000)
            await self._after_navigate(page)
            if _SMARTAPPLY_HOST in page.url:
                return

        # --- Strategy 2: click the button; handle redirect OR new tab/popup ---
        apply_selectors = [
            "button[aria-label='Apply now']",
            "button[aria-label*='Apply now']",
            "#indeedApplyButton",
            "button:has-text('Apply now')",
        ]

        context = page.context
        clicked = False
        # Log all buttons visible on the page for diagnosis
        try:
            btns = await page.evaluate(
                "() => Array.from(document.querySelectorAll('button')).map(b => b.outerHTML.slice(0, 120))"
            )
            logger.debug("Buttons on page: %s", btns[:8])
        except Exception:
            pass

        for selector in apply_selectors:
            try:
                await page.wait_for_selector(selector, timeout=10000)
                logger.debug("Found Apply button: %s", selector)
                # Listen for a popup before clicking so we don't miss it
                async with context.expect_page(timeout=8000) as popup_info:
                    await page.click(selector)
                popup_page = await popup_info.value
                logger.debug("Apply opened new tab: %s", popup_page.url[:80])
                # Migrate — use the popup page from here on
                await popup_page.wait_for_load_state("domcontentloaded", timeout=30000)
                # Swap page reference by navigating the original page to the popup URL
                popup_url = popup_page.url
                await popup_page.close()
                await page.goto(popup_url, wait_until="domcontentloaded", timeout=30000)
                await self._after_navigate(page)
                clicked = True
                break
            except Exception as exc:
                logger.debug("selector %r failed: %s", selector, exc)
                # No popup — button may redirect in-place, or timed out
                if not clicked:
                    try:
                        await page.wait_for_selector(selector, timeout=3000)
                        await page.click(selector)
                        logger.debug("Clicked Apply button (in-place): %s", selector)
                        clicked = True
                        break
                    except Exception:
                        continue

        # Wait for SmartApply host AND for the React app to leave the applybyapplyablejobid
        # loading URL and land on the first real form step (can take 15-20s)
        for _ in range(60):
            url = page.url
            if _SMARTAPPLY_HOST in url and "applybyapplyablejobid" not in url:
                return
            await asyncio.sleep(0.5)
        logger.warning("Still not on smartapply form step after 30s: %s", page.url)

    async def _extract_smartapply_url(self, page) -> str | None:
        """Extract the smartapply URL from the Apply button without clicking it.

        Indeed embeds the full apply URL in data attributes on the button or
        in the page's JSON-LD / window.__initialData. Returns None if not found.
        """
        # Wait for React to render the Apply button
        try:
            await page.wait_for_selector(
                "button[aria-label='Apply now'], #indeedApplyButton, [data-indeed-apply-joburl]",
                timeout=15000,
            )
        except Exception:
            return None

        return await page.evaluate("""
            () => {
                // Check common data attributes
                const selectors = [
                    '[data-indeed-apply-joburl]',
                    '[data-apply-url]',
                    '#indeedApplyButton',
                ];
                for (const sel of selectors) {
                    const el = document.querySelector(sel);
                    if (!el) continue;
                    const url = el.getAttribute('data-indeed-apply-joburl')
                             || el.getAttribute('data-apply-url')
                             || el.getAttribute('href');
                    if (url && url.includes('smartapply')) return url;
                }

                // Try the page's inline JSON (window.__initialData or similar)
                const scripts = Array.from(document.querySelectorAll('script[type="application/json"]'));
                for (const s of scripts) {
                    try {
                        const text = s.textContent;
                        const match = text.match(/"(https:\\/\\/smartapply\\.indeed\\.com[^"]+)"/);
                        if (match) return match[1].replace(/\\\\u002F/g, '/');
                    } catch {}
                }

                // Try window.__initialData
                try {
                    const data = JSON.stringify(window.__initialData || {});
                    const match = data.match(/"(https:\\/\\/smartapply\\.indeed\\.com[^"]+)"/);
                    if (match) return decodeURIComponent(match[1]);
                } catch {}

                return null;
            }
        """)

    async def _advance_to_questions(self, page, current_url: str) -> bool:
        """Click 'Next'/'Continue' buttons until we reach the questions page or run out."""
        if _POST_APPLY_PATH in current_url or "post-apply" in current_url:
            return False

        # These steps are pre-filled and just need to be advanced through
        skippable = [
            "profile-location",
            "contact-info-module",
            "resume-selection-module",
            "resume-module",
        ]
        for _ in range(10):
            current = page.url
            if "questions-module/questions" in current:
                return True
            if _POST_APPLY_PATH in current:
                return False

            # Check if current step is skippable
            is_skippable = any(s in current for s in skippable)
            if is_skippable:
                # Resume selection requires picking a resume before Continue appears
                if "resume-selection-module" in current:
                    await self._select_first_resume(page)
                if not await self._click_next(page):
                    break
                await page.wait_for_load_state("domcontentloaded", timeout=10000)
                await self._human_delay(500, 1200)
            else:
                break

        return "questions-module/questions" in page.url

    async def _scrape_question_page(self, page) -> list[FormQuestion]:
        """Extract FormQuestion objects from the current SmartApply question page.

        SmartApply renders questions as inputs with name='q_<hash>' — there are
        no reliable container selectors (no fieldset, no data-testid="question-block").
        This method groups inputs by name and resolves each label from the DOM.
        """
        raw = await page.evaluate("""
            () => {
                const questions = [];
                const seen = new Set();

                const allInputs = Array.from(document.querySelectorAll(
                    'input[name^="q_"], textarea[name^="q_"], select[name^="q_"]'
                ));

                for (const inp of allInputs) {
                    const name = inp.name;
                    if (!name || seen.has(name)) continue;
                    seen.add(name);

                    // Find question label text.
                    // SmartApply wraps each question in [data-testid="input-{name}"].
                    // For radio/checkbox groups the "label" is text in the container
                    // that appears before the option labels.
                    let labelText = '';
                    const container = document.querySelector(`[data-testid="input-${name}"]`);
                    if (container) {
                        // Walk immediate children: find first one that has no radio/checkbox inputs
                        for (const child of container.children) {
                            if (!child.querySelector('input[type="radio"], input[type="checkbox"]')
                                && !child.querySelector('label')) {
                                const t = child.innerText?.trim();
                                if (t) { labelText = t; break; }
                            }
                        }
                        // Fallback: first text node in the container
                        if (!labelText) {
                            for (const node of container.childNodes) {
                                if (node.nodeType === 3 && node.textContent.trim()) {
                                    labelText = node.textContent.trim(); break;
                                }
                            }
                        }
                    }
                    // Fallback chain: label[for=id], aria-labelledby, closest label
                    if (!labelText && inp.id) {
                        const lbl = document.querySelector(`label[for="${inp.id}"]`);
                        if (lbl) labelText = lbl.innerText?.trim() || '';
                    }
                    if (!labelText && inp.getAttribute('aria-labelledby')) {
                        const lblEl = document.getElementById(inp.getAttribute('aria-labelledby'));
                        if (lblEl) labelText = lblEl.innerText?.trim() || '';
                    }
                    if (!labelText) {
                        const lbl = inp.closest('label');
                        if (lbl) labelText = lbl.innerText?.trim() || '';
                    }
                    // Strip trailing asterisk / nbsp (required marker)
                    labelText = labelText.replace(/[\u00a0 \t*]+$/, '').trim();
                    if (!labelText) continue;

                    const required = inp.required || inp.getAttribute('aria-required') === 'true';

                    if (inp.type === 'radio') {
                        const radios = Array.from(document.querySelectorAll(`input[type="radio"][name="${name}"]`));
                        const options = radios.map(r => {
                            let optLabel = r.value;
                            if (r.id) {
                                const l = document.querySelector(`label[for="${r.id}"]`);
                                if (l) optLabel = l.innerText?.trim() || r.value;
                            }
                            return { label: optLabel, value: r.value };
                        });
                        questions.push({ name, label: labelText, field_type: 'multi_value_single_select', required: !!required, options });

                    } else if (inp.type === 'checkbox') {
                        const boxes = Array.from(document.querySelectorAll(`input[type="checkbox"][name="${name}"]`));
                        const options = boxes.map(b => ({ label: b.value, value: b.value }));
                        questions.push({ name, label: labelText, field_type: 'multi_value_multi_select', required: !!required, options });

                    } else if (inp.tagName === 'SELECT') {
                        const options = Array.from(inp.options)
                            .filter(o => o.value)
                            .map(o => ({ label: o.text.trim(), value: o.value }));
                        questions.push({ name, label: labelText, field_type: 'multi_value_single_select', required: !!required, options });

                    } else if (inp.tagName === 'TEXTAREA') {
                        questions.push({ name, label: labelText, field_type: 'textarea', required: !!required, options: [] });

                    } else {
                        questions.push({ name, label: labelText, field_type: 'input_text', required: !!required, options: [] });
                    }
                }

                return questions;
            }
        """)
        return [
            FormQuestion(
                name=q["name"],
                label=q["label"],
                field_type=q["field_type"],
                required=q["required"],
                options=[QuestionOption(label=o["label"], value=o["value"]) for o in q.get("options", [])],
            )
            for q in raw
        ]

    async def _select_first_resume(self, page) -> None:
        """Select a resume on the resume-selection step so Continue becomes active.

        Prefers the uploaded file (value='file') over the Indeed structured resume.
        Uses JavaScript click on the label to avoid hidden-input visibility issues.
        """
        selected = await page.evaluate("""
            () => {
                // Prefer the uploaded file option
                const fileInput = document.querySelector('input[type="radio"][value="file"]');
                if (fileInput) {
                    const lbl = document.querySelector(`label[for="${fileInput.id}"]`);
                    if (lbl) { lbl.click(); return 'file'; }
                }
                // Fall back to first available radio label
                const anyInput = document.querySelector('input[type="radio"]');
                if (anyInput) {
                    const lbl = document.querySelector(`label[for="${anyInput.id}"]`);
                    if (lbl) { lbl.click(); return 'first'; }
                }
                return null;
            }
        """)
        if selected:
            logger.debug("Resume selection: clicked %s option", selected)
            await asyncio.sleep(0.5)

    async def _click_next(self, page) -> bool:
        """Click the next/continue button and wait for the SPA route to change.

        SmartApply uses client-side routing — wait_for_load_state doesn't detect
        route transitions. We record the URL before clicking and poll until it
        changes (up to 10s) to confirm navigation actually happened.

        Iterates through all matches for each selector to find the first visible
        one — SmartApply renders multiple hidden Continue buttons in the DOM.
        """
        url_before = page.url
        selectors = [
            "button[data-testid='next-button']",
            "button[data-testid='continue-button']",
            "button:has-text('Next')",
            "button:has-text('Continue')",
            "button[type='submit']:has-text('Next')",
            "button[type='submit']:has-text('Continue')",
        ]
        clicked = False
        for selector in selectors:
            try:
                locator = page.locator(selector)
                count = await locator.count()
                for i in range(count):
                    btn = locator.nth(i)
                    if await btn.is_visible(timeout=300):
                        await btn.click()
                        clicked = True
                        break
            except Exception:
                continue
            if clicked:
                break

        if not clicked:
            # JS fallback — find the first visible Continue/Next button
            clicked = await page.evaluate("""
                () => {
                    for (const btn of document.querySelectorAll('button')) {
                        if (btn.offsetParent !== null && !btn.disabled &&
                            /^(Continue|Next)$/i.test(btn.innerText.trim())) {
                            btn.click();
                            return true;
                        }
                    }
                    return false;
                }
            """)

        if not clicked:
            return False

        # Wait for SPA URL change (client-side routing)
        for _ in range(20):  # up to 10s
            await asyncio.sleep(0.5)
            if page.url != url_before:
                logger.debug("_click_next: navigated %s → %s", url_before.split("/")[-1], page.url.split("/")[-1])
                return True

        # URL didn't change — button may have triggered validation, not navigation
        logger.debug("_click_next: URL unchanged after click on %s", url_before)
        return True  # still return True — caller should check URL in next iteration

    # ------------------------------------------------------------------
    # Async implementation — submit
    # ------------------------------------------------------------------

    async def _async_submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        apply_url = job["apply_url"]
        notes_parts: list[str] = []

        page = await self._browser.get_page()

        async def _accept_dialog_sub(d):
            try:
                await d.accept()
            except Exception:
                pass
        page.on("dialog", lambda d: asyncio.create_task(_accept_dialog_sub(d)))

        try:
            await self._human_delay(500, 1500)
            await page.goto(apply_url, wait_until="domcontentloaded", timeout=30000)
            await self._after_navigate(page)
            await self._human_delay()
            await self._wait_for_smartapply(page)

            # Walk through all form steps
            for _ in range(30):  # safety cap
                url = page.url
                logger.debug("Submit loop step: %s", url)

                if _POST_APPLY_PATH in url or "post-apply" in url:
                    logger.info(
                        "Application submitted to Indeed",
                        extra={"phase": "indeed", "action": "submitted", "job_id": job["id"]},
                    )
                    return ApplicationResult(
                        success=True,
                        adapter="indeed",
                        external_id=None,
                        notes="\n".join(notes_parts) or None,
                    )

                # OTP check — handle before anything else
                if await self._has_otp_field(page):
                    await self._fill_otp(page)

                if "profile-location" in url or "contact-info-module" in url:
                    # Pre-filled — just advance
                    if not await self._click_next(page):
                        break

                elif "resume-selection-module" in url or "resume-module/relevant-experience" in url:
                    await self._handle_resume_step(page, filled_form)
                    if not await self._click_next(page):
                        break

                elif "questions-module/intervention" in url:
                    tags = await self._handle_intervention(page)
                    if tags:
                        notes_parts.append(f"Intervention: {tags}")

                elif "questions-module/supporting-info" in url:
                    await self._handle_supporting_info(page, job)
                    if not await self._click_next(page):
                        break

                elif "questions-module/questions" in url:
                    await self._fill_question_page(page, filled_form)
                    if not await self._click_next(page):
                        break

                elif "review-module" in url or "review" in url:
                    # CaptchaSolverError propagates up → ApplicationRunner marks failed
                    await self._captcha.solve(page)
                    await self._click_submit(page)

                else:
                    # Unknown step — try to advance
                    if not await self._click_next(page):
                        break

                await self._human_delay(400, 1000)

            # If we get here without hitting post-apply, something went wrong
            logger.warning(
                "Submit loop ended without post-apply confirmation: %s",
                page.url,
                extra={"phase": "indeed", "action": "submit_loop_end", "job_id": job["id"]},
            )
            return ApplicationResult(
                success=False,
                adapter="indeed",
                external_id=None,
                notes=f"Did not reach post-apply page. Last URL: {page.url}",
            )

        finally:
            await page.close()

    async def _has_otp_field(self, page) -> bool:
        """Return True if an OTP input is present on the page."""
        try:
            el = page.locator("input[name='otp'], input[name='verificationCode'], input[name='verification_code'], input[id*='otp'], input[placeholder*='verification code' i], input[placeholder*='one-time' i]")
            return await el.count() > 0
        except Exception:
            return False

    async def _fill_otp(self, page) -> None:
        """Poll Gmail for an Indeed OTP and fill it into the page."""
        if self._gmail is None:
            raise RuntimeError(
                "OTP required but no GmailClient configured. "
                "Set gmail_client_id/secret/refresh_token in CredentialsStore."
            )

        logger.info(
            "OTP field detected — polling Gmail",
            extra={"phase": "indeed", "action": "otp_poll"},
        )

        otp_code = None
        deadline = time.time() + 60  # 60s timeout
        while time.time() < deadline:
            messages = self._gmail.search_messages(_OTP_QUERY, max_results=3)
            for msg in messages:
                subject = _get_email_subject(msg)
                m = _OTP_REGEX.search(subject)
                if m:
                    otp_code = m.group(1)
                    break
            if otp_code:
                break
            await asyncio.sleep(5)

        if otp_code is None:
            raise RuntimeError("OTP not received within 60 seconds")

        logger.info(
            "OTP received — filling form",
            extra={"phase": "indeed", "action": "otp_fill"},
        )
        otp_input = page.locator(
            "input[name='otp'], input[name='verificationCode'], input[name='verification_code'], input[id*='otp'], input[placeholder*='verification code' i], input[placeholder*='one-time' i]"
        ).first
        await otp_input.fill(otp_code)
        await self._click_next(page)
        await page.wait_for_load_state("domcontentloaded", timeout=10000)

    async def _handle_resume_step(self, page, filled_form: FilledForm) -> None:
        """Select or upload the CV on the resume step."""
        resume_path = getattr(filled_form, "resume_path", None)
        if resume_path:
            from pathlib import Path
            filename = Path(resume_path).name

            try:
                # Look for an existing uploaded resume matching the filename
                resume_option = page.locator(f"[data-testid*='resume'], label:has-text('{filename}')")
                if await resume_option.count() > 0:
                    await resume_option.first.click(timeout=3000)
                    return
            except Exception:
                pass

            # Upload if not found
            try:
                file_input = page.locator("input[type='file']")
                if await file_input.count() > 0:
                    await file_input.set_input_files(resume_path, timeout=5000)
                    return
            except Exception as exc:
                logger.debug("Resume upload failed: %s", exc)

        # No path or upload failed — select the first available radio option
        await self._select_first_resume(page)

    async def _handle_intervention(self, page) -> str:
        """Handle the disqualification intervention page. Always proceeds.

        Returns the tag text (e.g. 'Language: Afrikaans (Required)') for notes.
        """
        tag_text = ""
        try:
            tag_el = page.locator(".icl-u-textColor--error, [data-testid*='disqualify'], .css-intervention")
            if await tag_el.count() > 0:
                tag_text = (await tag_el.first.inner_text()).strip()
        except Exception:
            pass

        logger.info(
            "Intervention page — clicking 'Apply anyway'",
            extra={"phase": "indeed", "action": "intervention", "tag": tag_text},
        )

        # Click "Apply anyway" or equivalent
        selectors = [
            "button:has-text('Apply anyway')",
            "button:has-text('Continue anyway')",
            "button:has-text('Keep applying')",
            "a:has-text('Apply anyway')",
        ]
        for selector in selectors:
            try:
                btn = page.locator(selector).first
                if await btn.is_visible(timeout=2000):
                    await btn.click()
                    await page.wait_for_load_state("domcontentloaded", timeout=10000)
                    return tag_text
            except Exception:
                continue

        # Fallback — try generic continue
        await self._click_next(page)
        await page.wait_for_load_state("domcontentloaded", timeout=10000)
        return tag_text

    async def _handle_supporting_info(self, page, job: dict) -> None:
        """Fill the 'reason for applying' textarea."""
        if self._llm is not None:
            reason = self._llm.complete(
                f"Write a 1-2 sentence reason for applying to {job.get('title', 'this role')} "
                f"at {job.get('company', 'this company')}. "
                "Be genuine and specific. No filler phrases like 'I am excited to apply'."
            )
        else:
            company = job.get("company", "the company")
            reason = (
                f"Strong interest in the {job.get('title', 'role')} opportunity "
                f"and {company}'s work."
            )

        # Find and fill the textarea
        try:
            textarea = page.locator("textarea").first
            await textarea.fill(reason, timeout=5000)
        except Exception as exc:
            logger.debug("Could not fill reason textarea: %s", exc)

    async def _human_type(self, page, locator, text: str) -> None:
        """Type text character-by-character with random delays to mimic a human.

        Moves the mouse to the field first, then types each character with a
        50–150ms inter-keystroke delay and an occasional longer pause.
        """
        try:
            box = await locator.bounding_box()
            if box:
                x = box["x"] + random.uniform(box["width"] * 0.2, box["width"] * 0.8)
                y = box["y"] + random.uniform(box["height"] * 0.2, box["height"] * 0.8)
                await page.mouse.move(x, y)
                await asyncio.sleep(random.uniform(0.1, 0.3))
            await locator.click(timeout=3000)
            await asyncio.sleep(random.uniform(0.1, 0.25))
        except Exception:
            pass

        for char in text:
            await page.keyboard.type(char)
            delay = random.uniform(0.04, 0.15)
            # occasional longer pause — like thinking between words
            if char == " " and random.random() < 0.2:
                delay += random.uniform(0.1, 0.3)
            await asyncio.sleep(delay)

    async def _fill_question_page(self, page, filled_form: FilledForm) -> None:
        """Fill answers on a SmartApply screening questions page.

        Queries input[name^="q_"] elements directly (SmartApply's DOM structure
        has no reliable question-block containers). Each unique name is matched
        against filled_form.answers. Radio inputs are CSS-hidden — we click the
        label instead.
        """
        answers_by_name = {a.name: a for a in filled_form.answers}

        # Wait for React to render form inputs before querying
        try:
            await page.wait_for_selector(
                'input[name^="q_"], textarea[name^="q_"], select[name^="q_"]',
                timeout=8000,
            )
        except Exception:
            logger.debug("No q_ inputs appeared within 8s — page may have no questions")
            return

        # Collect all unique q_* names present on this page
        names: list[str] = await page.evaluate("""
            () => {
                const seen = new Set();
                const result = [];
                for (const el of document.querySelectorAll(
                    'input[name^="q_"], textarea[name^="q_"], select[name^="q_"]'
                )) {
                    if (!seen.has(el.name)) { seen.add(el.name); result.push(el.name); }
                }
                return result;
            }
        """)

        for name in names:
            answer = answers_by_name.get(name)
            if answer is None:
                logger.debug("No answer for field %s — skipping", name)
                continue

            value = str(answer.value) if answer.value is not None else ""
            if not value:
                continue

            try:
                await self._fill_field_by_name(page, name, value)
            except Exception as exc:
                logger.debug("Could not fill field %s: %s", name, exc)

    async def _fill_field_by_name(self, page, name: str, value: str) -> None:
        """Fill a single SmartApply field identified by its q_ name attribute."""
        # Determine field type from the DOM
        field_info: dict = await page.evaluate("""
            ([name]) => {
                const inputs = Array.from(document.querySelectorAll(
                    `input[name="${name}"], textarea[name="${name}"], select[name="${name}"]`
                ));
                if (!inputs.length) return {type: null};
                const first = inputs[0];
                const tag = first.tagName.toLowerCase();
                if (tag === 'select') return {type: 'select'};
                if (tag === 'textarea') return {type: 'textarea'};
                const itype = first.type || 'text';
                if (itype === 'radio') {
                    // collect option values and label texts
                    const opts = inputs.map(inp => {
                        const lbl = document.querySelector(`label[for="${inp.id}"]`);
                        return {value: inp.value, label: lbl ? lbl.innerText.trim() : '', id: inp.id};
                    });
                    return {type: 'radio', options: opts};
                }
                if (itype === 'checkbox') return {type: 'checkbox', id: first.id};
                return {type: 'text', id: first.id};
            }
        """, [name])

        ftype = field_info.get("type")
        if ftype is None:
            return

        if ftype == "radio":
            # Match by value or label text (case-insensitive prefix match)
            options = field_info.get("options", [])
            matched_id = None
            value_lower = value.lower()
            # Pass 1: exact value or label match
            for opt in options:
                if opt["value"].lower() == value_lower or opt["label"].lower() == value_lower:
                    matched_id = opt["id"]
                    break
            # Pass 2: label starts with / contains value
            if not matched_id:
                for opt in options:
                    lbl = opt["label"].lower()
                    if lbl.startswith(value_lower) or value_lower in lbl:
                        matched_id = opt["id"]
                        break
            # Pass 3: value contains the label (e.g. answer "1 month" vs option "2-4 weeks")
            # pick first option whose label words appear in value or vice-versa
            if not matched_id and options:
                for opt in options:
                    lbl_words = set(opt["label"].lower().split())
                    val_words = set(value_lower.split())
                    if lbl_words & val_words:
                        matched_id = opt["id"]
                        break

            if matched_id:
                # Radio inputs are CSS-hidden — click the label
                await self._human_delay(80, 250)
                clicked = await page.evaluate("""
                    (id) => {
                        const lbl = document.querySelector(`label[for="${id}"]`);
                        if (lbl) { lbl.click(); return true; }
                        const inp = document.getElementById(id);
                        if (inp) { inp.click(); return true; }
                        return false;
                    }
                """, matched_id)
                if clicked:
                    logger.debug("Radio %s → '%s'", name, value)
            else:
                logger.debug("No radio match for %s value=%r (options=%s)", name, value, [o["label"] for o in options])

        elif ftype == "select":
            locator = page.locator(f"select[name='{name}']").first
            await self._human_delay(80, 200)
            try:
                await locator.select_option(label=value, timeout=3000)
            except Exception:
                await locator.select_option(value=value, timeout=3000)
            logger.debug("Select %s → '%s'", name, value)

        elif ftype == "textarea":
            locator = page.locator(f"textarea[name='{name}']").first
            await locator.clear()
            await self._human_type(page, locator, value)
            logger.debug("Textarea %s → '%s'", name, value[:60])

        else:  # text, number, email, date, etc.
            # Always use name-based selector — React generates IDs like ":ro:"
            # which contain colons that break CSS ID selectors.
            locator = page.locator(f"input[name='{name}'], textarea[name='{name}']").first
            await locator.clear()
            await self._human_type(page, locator, value)
            logger.debug("Text %s → '%s'", name, value)

    async def _click_submit(self, page) -> None:
        """Click the final submit button on the review page."""
        selectors = [
            "button[data-testid='submit-button']",
            "button:has-text('Submit')",
            "button:has-text('Submit application')",
            "button:has-text('Apply')",
            "button[type='submit']",
        ]
        for selector in selectors:
            try:
                btn = page.locator(selector).first
                if await btn.is_visible(timeout=2000):
                    await btn.click()
                    await page.wait_for_load_state("domcontentloaded", timeout=30000)
                    return
            except Exception:
                continue


# ------------------------------------------------------------------
# Helper
# ------------------------------------------------------------------

def _get_email_subject(message: dict) -> str:
    """Extract the Subject header from a Gmail message dict."""
    headers = message.get("payload", {}).get("headers", [])
    for h in headers:
        if h.get("name", "").lower() == "subject":
            return h.get("value", "")
    return ""
