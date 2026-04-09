"""
Hire Resolve ATS adapter — Simplify HR platform.

Fetches the Hire Resolve / Simplify HR apply form and returns a FormSpec with
standard application fields (name, email, phone, gender, nationality, work eligibility).
Apply page is at hireresolve.simplify.hr.

Credentials: none required — public apply form.
"""

from __future__ import annotations

import logging
from urllib.parse import urlparse

import httpx

from envoy.ats.base import ATSAdapter, ATSBlockedError
from envoy.ats.schemas import (
    FormQuestion,
    FormSpec,
    QuestionOption,
)

logger = logging.getLogger("envoy.ats.hire_resolve")

_SIMPLIFY_BASE = "https://hireresolve.simplify.hr"
_TIMEOUT = 30.0
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# Standard form questions returned by every Hire Resolve / Simplify HR apply form
_STANDARD_QUESTIONS: list[FormQuestion] = [
    FormQuestion(
        name="ApplicationForm.FirstName",
        label="First Name",
        field_type="input_text",
        required=True,
    ),
    FormQuestion(
        name="ApplicationForm.LastName",
        label="Last Name",
        field_type="input_text",
        required=True,
    ),
    FormQuestion(
        name="ApplicationForm.Email",
        label="Email",
        field_type="input_text",
        required=True,
    ),
    FormQuestion(
        name="ApplicationForm.Phone",
        label="Phone",
        field_type="input_text",
        required=True,
    ),
    FormQuestion(
        name="ApplicationForm.GenderId",
        label="Gender",
        field_type="multi_value_single_select",
        required=True,
        options=[
            QuestionOption(label="Male", value="1"),
            QuestionOption(label="Female", value="2"),
        ],
    ),
    FormQuestion(
        name="ApplicationForm.NationalityId",
        label="Nationality",
        field_type="multi_value_single_select",
        required=True,
        options=[
            QuestionOption(label="South Africa", value="1"),
        ],
    ),
    FormQuestion(
        name="ApplicationForm.WorkEligibilityId",
        label="Work Eligibility",
        field_type="multi_value_single_select",
        required=True,
        options=[
            QuestionOption(label="I am a citizen or have permanent residence", value="1"),
            QuestionOption(label="I have a work visa for this country", value="2"),
            QuestionOption(label="I require sponsorship to be eligible to work in this country", value="3"),
        ],
    ),
    FormQuestion(
        name="cvUpload",
        label="Resume",
        field_type="input_file",
        required=True,
    ),
]


class HireResolveATSAdapter(ATSAdapter):
    """Apply adapter for Hire Resolve jobs via their Simplify HR ATS instance.

    Pure httpx — no browser or credentials required.
    """

    def detect(self, apply_url: str) -> bool:
        """Return True for hireresolve.simplify.hr URLs."""
        return "hireresolve.simplify.hr" in apply_url.lower()

    def get_form(self, job: dict) -> FormSpec:
        """Return a FormSpec with standard Simplify HR apply fields.

        Fetches the apply page to validate the vacancy code and confirm
        the form is accessible.  Raises ATSBlockedError if the page is
        unreachable or the vacancy has expired.
        """
        apply_url = job.get("apply_url", "")
        code = _extract_vacancy_code(apply_url)
        if not code:
            raise ATSBlockedError(
                f"Cannot extract vacancy code from apply_url: {apply_url!r}"
            )

        apply_page_url = f"{_SIMPLIFY_BASE}/Vacancy/Apply/{code}"
        logger.debug(
            "HireResolveATSAdapter.get_form: fetching %s",
            apply_page_url,
            extra={"phase": "ats", "action": "get_form", "code": code},
        )

        try:
            resp = httpx.get(
                apply_page_url,
                headers={"User-Agent": _USER_AGENT},
                timeout=_TIMEOUT,
                follow_redirects=True,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise ATSBlockedError(
                f"HireResolve: failed to reach apply page {apply_page_url!r}: {exc}"
            ) from exc

        if resp.status_code != 200:
            raise ATSBlockedError(
                f"HireResolve: apply page returned HTTP {resp.status_code} "
                f"for {apply_page_url!r}"
            )

        if "apply for" not in resp.text.lower():
            # Likely expired or redirected to home page
            raise ATSBlockedError(
                f"HireResolve: apply page does not look like an application form "
                f"(URL: {apply_page_url!r})"
            )

        return FormSpec(
            job_id=job.get("id", 0),
            ats_type="hire_resolve",
            board_token=code,
            questions=list(_STANDARD_QUESTIONS),
        )


# ── Helpers ───────────────────────────────────────────────────────────────────


def _extract_vacancy_code(url: str) -> str | None:
    """Extract the vacancy code from a Simplify HR URL.

    Handles both:
      https://hireresolve.simplify.hr/vacancy/ndvtnr  → "ndvtnr"
      https://hireresolve.simplify.hr/Vacancy/Apply/ndvtnr → "ndvtnr"
    """
    if not url:
        return None
    try:
        parts = [p for p in urlparse(url).path.split("/") if p]
        return parts[-1] if parts else None
    except Exception:
        return None


