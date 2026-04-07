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

from envoy.ats.base import ATSAdapter, ATSBlockedError
from envoy.ats.schemas import (
    ApplicationResult,
    FilledForm,
    FormQuestion,
    FormSpec,
    QuestionOption,
)

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager

logger = logging.getLogger("envoy.ats.smartrecruiters")

_ONECLICK_HOST = "jobs.smartrecruiters.com"
_CONTEXT_READY_TIMEOUT = 15_000  # ms to wait for __OC_CONTEXT__ to appear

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


class SmartRecruitersATSAdapter(ATSAdapter):
    """Playwright-driven ATS adapter for SmartRecruiters oneclick-ui."""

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

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Fill and submit the SmartRecruiters application via Playwright.

        # TODO Phase 3-SR-submit: implement Playwright-based form filling.
        #
        # Submission requires:
        # 1. Navigate to apply_url (DataDome cookies in persistent Chrome profile)
        # 2. Wait for __OC_CONTEXT__ and Angular app to render
        # 3. Fill standard fields in shadow DOM (spl-input host elements)
        # 4. Answer screening questions (radio / text / select)
        # 5. Click Next → navigate to /screening
        # 6. Accept privacy consent checkbox
        # 7. Click Submit
        # 8. Wait for /post-apply route or success indicator
        # 9. Return ApplicationResult(success=True, external_id=...)
        #
        # Shadow DOM interaction pattern:
        #   host = page.locator("spl-input").nth(i)
        #   input = host.locator("css=input")   (Playwright pierces shadow DOM)
        #
        # Seon session token is generated by the Angular app automatically —
        # no manual handling needed when submitting via page.click().
        #
        # Expected success indicator: URL contains "/post-apply" or page
        # title contains "Application submitted".
        """
        raise NotImplementedError(
            "SmartRecruiters submit() requires Playwright form-filling — "
            "see TODO comment in envoy/ats/smartrecruiters.py"
        )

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
            await page.goto(apply_url, wait_until="domcontentloaded", timeout=30_000)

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


# ── Internal helpers ──────────────────────────────────────────────────────────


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
            options = [
                QuestionOption(label=str(opt.get("label", "")), value=str(opt.get("id", "")))
                for opt in (q.get("answerOptions") or [])
            ]
        elif sr_type == "radio":
            raw_opts = q.get("answerOptions") or []
            if raw_opts:
                options = [
                    QuestionOption(label=str(opt.get("label", "")), value=str(opt.get("id", "")))
                    for opt in raw_opts
                ]
            else:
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
