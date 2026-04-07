"""
Hire Resolve ATS adapter — Simplify HR platform.

Hire Resolve posts jobs on hireresolve.co.za (WP Job Manager) with apply URLs
pointing to their Simplify HR ATS instance at hireresolve.simplify.hr.

Apply flow (pure httpx, no Playwright — Level 1):
  1. GET https://hireresolve.simplify.hr/Vacancy/Apply/{code}
     → extracts CSRF token (__RequestVerificationToken) + session cookie

  2. POST https://hireresolve.simplify.hr/File/UploadCv
     multipart with CV file
     → returns JSON: {"fileId": <int>, "fileName": "<str>"}

  3. POST https://hireresolve.simplify.hr/Vacancy/Apply/{code}
     form fields including UploadedCvFileId from step 2
     → success: final URL contains "ApplicationSuccess" or "SuccessApply"
                or response body contains "application has been submitted"

Form fields:
    __RequestVerificationToken  — .NET anti-forgery token from page
    ApplicationForm.FirstName   — from candidate profile
    ApplicationForm.LastName    — from candidate profile
    ApplicationForm.Email       — from candidate profile
    ApplicationForm.Phone       — from candidate profile
    ApplicationForm.GenderId    — 1=Male, 2=Female
    ApplicationForm.NationalityId — 1=South Africa (default)
    ApplicationForm.WorkEligibilityId — 1=citizen/PR, 2=visa, 3=sponsorship
    ApplicationForm.SaIdNumber  — optional, left blank
    ApplicationForm.UploadedCvFileId — from step 2
    ApplicationForm.CvTempFileName   — from step 2
    ApplicationForm.AcceptTermsConditions — "true"
    ApplicationForm.IsEmbedded  — "False"
    ApplicationForm.CityId      — blank (not required)
    ApplicationForm.ProvinceId  — blank (not required)

Credentials: none required — public apply form, no account needed.
"""

from __future__ import annotations

import json
import logging
import re
from urllib.parse import urlparse

import httpx

from envoy.ats.base import ATSAdapter, ATSBlockedError
from envoy.ats.schemas import (
    ApplicationResult,
    FilledAnswer,
    FilledForm,
    FormQuestion,
    FormSpec,
    QuestionOption,
)

logger = logging.getLogger("envoy.ats.hire_resolve")

_SIMPLIFY_BASE = "https://hireresolve.simplify.hr"
_UPLOAD_URL = f"{_SIMPLIFY_BASE}/File/UploadCv"
_TIMEOUT = 30.0
_MAX_RETRIES = 3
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

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Submit a Hire Resolve application via Simplify HR.

        Three-step flow:
          1. GET apply page → CSRF token + session cookie
          2. POST /File/UploadCv → file ID
          3. POST apply page → confirm success
        """
        code = filled_form.form_spec.board_token or _extract_vacancy_code(
            job.get("apply_url", "")
        )
        if not code:
            return ApplicationResult(
                success=False,
                adapter="hire_resolve",
                external_id=None,
                notes=f"Cannot extract vacancy code from apply_url: {job.get('apply_url')!r}",
            )

        apply_page_url = f"{_SIMPLIFY_BASE}/Vacancy/Apply/{code}"

        # Step 1: GET apply page — acquire CSRF token + session cookie
        try:
            page_resp = httpx.get(
                apply_page_url,
                headers={"User-Agent": _USER_AGENT},
                timeout=_TIMEOUT,
                follow_redirects=True,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            return ApplicationResult(
                success=False,
                adapter="hire_resolve",
                external_id=None,
                notes=f"Failed to load apply page: {exc}",
            )

        if page_resp.status_code != 200:
            return ApplicationResult(
                success=False,
                adapter="hire_resolve",
                external_id=None,
                notes=f"Apply page returned HTTP {page_resp.status_code}",
            )

        csrf_token = _extract_csrf_token(page_resp.text)
        if not csrf_token:
            return ApplicationResult(
                success=False,
                adapter="hire_resolve",
                external_id=None,
                notes="Could not extract CSRF token from apply page",
            )

        session_cookies = dict(page_resp.cookies)

        # Step 2: Upload CV
        resume_path = filled_form.resume_path
        if not resume_path:
            return ApplicationResult(
                success=False,
                adapter="hire_resolve",
                external_id=None,
                notes="No resume_path in FilledForm — cannot upload CV",
            )

        try:
            file_id, file_name = _upload_cv(resume_path, session_cookies, apply_page_url)
        except ATSBlockedError as exc:
            return ApplicationResult(
                success=False,
                adapter="hire_resolve",
                external_id=None,
                notes=str(exc),
            )

        # Step 3: POST application form
        answers_by_name = {a.name: a.value for a in filled_form.answers}

        form_data = {
            "__RequestVerificationToken": csrf_token,
            "ApplicationForm.IsEmbedded": "False",
            "ApplicationForm.CityId": "",
            "ApplicationForm.ProvinceId": "",
            "ApplicationForm.FirstName": str(answers_by_name.get("ApplicationForm.FirstName", "")),
            "ApplicationForm.LastName": str(answers_by_name.get("ApplicationForm.LastName", "")),
            "ApplicationForm.Email": str(answers_by_name.get("ApplicationForm.Email", "")),
            "ApplicationForm.Phone": str(answers_by_name.get("ApplicationForm.Phone", "")),
            "ApplicationForm.GenderId": _resolve_gender(
                str(answers_by_name.get("ApplicationForm.GenderId", ""))
            ),
            "ApplicationForm.NationalityId": _resolve_nationality(
                str(answers_by_name.get("ApplicationForm.NationalityId", ""))
            ),
            "ApplicationForm.WorkEligibilityId": _resolve_work_eligibility(
                str(answers_by_name.get("ApplicationForm.WorkEligibilityId", ""))
            ),
            "ApplicationForm.SaIdNumber": "",
            "ApplicationForm.PassportNumber": "",
            "ApplicationForm.WorkPermitNumber": "",
            "ApplicationForm.UploadedCvFileId": str(file_id),
            "ApplicationForm.CvTempFileName": file_name,
            "ApplicationForm.AcceptTermsConditions": "true",
        }

        logger.info(
            "HireResolveATSAdapter: submitting application for vacancy %s",
            code,
            extra={"phase": "ats", "action": "submit", "code": code},
        )

        try:
            submit_resp = httpx.post(
                apply_page_url,
                data=form_data,
                cookies=session_cookies,
                headers={
                    "User-Agent": _USER_AGENT,
                    "Referer": apply_page_url,
                    "Content-Type": "application/x-www-form-urlencoded",
                },
                timeout=_TIMEOUT,
                follow_redirects=True,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            return ApplicationResult(
                success=False,
                adapter="hire_resolve",
                external_id=None,
                notes=f"Form submission network error: {exc}",
            )

        if _is_success_response(submit_resp):
            logger.info(
                "HireResolveATSAdapter: application submitted for vacancy %s",
                code,
                extra={"phase": "ats", "action": "submitted", "code": code},
            )
            return ApplicationResult(
                success=True,
                adapter="hire_resolve",
                external_id=code,
                notes=f"Applied via Simplify HR (vacancy: {code})",
            )

        # Non-success — extract validation errors if present
        errors = _extract_form_errors(submit_resp.text)
        logger.warning(
            "HireResolveATSAdapter: submission may have failed for %s — status=%d errors=%r",
            code,
            submit_resp.status_code,
            errors,
            extra={"phase": "ats", "action": "submit_error", "code": code},
        )
        return ApplicationResult(
            success=False,
            adapter="hire_resolve",
            external_id=None,
            notes=f"Submission returned HTTP {submit_resp.status_code}. "
                  f"Errors: {errors or 'unknown'}",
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


def _extract_csrf_token(html_text: str) -> str | None:
    """Extract the .NET anti-forgery token from the apply page HTML."""
    m = re.search(
        r'<input[^>]+name="__RequestVerificationToken"[^>]+value="([^"]+)"',
        html_text,
        re.IGNORECASE,
    )
    return m.group(1) if m else None


def _upload_cv(resume_path: str, session_cookies: dict, referer: str) -> tuple[int, str]:
    """Upload the CV file to Simplify HR.

    Returns (file_id, file_name).  Raises ATSBlockedError on failure.
    """
    import pathlib

    path = pathlib.Path(resume_path)
    if not path.exists():
        raise ATSBlockedError(f"Resume file not found: {resume_path!r}")

    suffix = path.suffix.lower() or ".pdf"
    mime = "application/pdf" if suffix == ".pdf" else "application/octet-stream"

    for attempt in range(1, _MAX_RETRIES + 1):
        try:
            with open(path, "rb") as fh:
                resp = httpx.post(
                    _UPLOAD_URL,
                    files={"cvUpload": (path.name, fh, mime)},
                    cookies=session_cookies,
                    headers={
                        "User-Agent": _USER_AGENT,
                        "Referer": referer,
                        "X-Requested-With": "XMLHttpRequest",
                    },
                    timeout=_TIMEOUT,
                    follow_redirects=False,
                )
            if resp.status_code == 200 and resp.headers.get("content-type", "").startswith("application/json"):
                data = resp.json()
                file_id = data.get("fileId")
                file_name = data.get("fileName", path.name)
                if file_id is not None:
                    logger.debug(
                        "HireResolve: CV uploaded — fileId=%s fileName=%s",
                        file_id,
                        file_name,
                        extra={"phase": "ats", "action": "cv_uploaded"},
                    )
                    return int(file_id), str(file_name)
            logger.warning(
                "HireResolve: CV upload attempt %d failed — HTTP %d",
                attempt,
                resp.status_code,
                extra={"phase": "ats", "action": "cv_upload_error"},
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            logger.debug(
                "HireResolve: CV upload attempt %d error: %s",
                attempt,
                exc,
                extra={"phase": "ats", "action": "cv_upload_error"},
            )

    raise ATSBlockedError(
        f"HireResolve: CV upload failed after {_MAX_RETRIES} attempts "
        f"to {_UPLOAD_URL!r}"
    )


def _resolve_gender(value: str) -> str:
    """Map a gender string or ID to the Simplify HR GenderId option value."""
    v = value.strip().lower()
    if v in ("1", "male", "m"):
        return "1"
    if v in ("2", "female", "f"):
        return "2"
    return ""  # leave unset — form may accept empty for optional


def _resolve_nationality(value: str) -> str:
    """Map nationality text/ID to NationalityId. Defaults to South Africa (1)."""
    v = value.strip()
    if v.isdigit():
        return v
    return "1"  # default: South Africa


def _resolve_work_eligibility(value: str) -> str:
    """Map work eligibility text/ID to WorkEligibilityId.

    Defaults to citizen/PR (1).  "sponsor" → 3 (requires sponsorship).
    """
    v = value.strip().lower()
    if v in ("3", "sponsor", "sponsorship") or "sponsor" in v:
        return "3"
    if v in ("2", "visa", "work visa") or "visa" in v:
        return "2"
    if v.isdigit():
        return v
    return "1"  # default: citizen or permanent residence


def _is_success_response(resp: httpx.Response) -> bool:
    """Return True if the submission response indicates success."""
    final_url = str(resp.url).lower()
    body_lower = resp.text.lower()
    return (
        "applicationsuccess" in final_url
        or "successapply" in final_url
        or "application has been submitted" in body_lower
        or "successfully applied" in body_lower
        or "thank you for applying" in body_lower
        or "your application" in body_lower and "received" in body_lower
    )


def _extract_form_errors(html_text: str) -> list[str]:
    """Extract visible validation error messages from the response HTML."""
    errors = re.findall(
        r'<span[^>]+class="[^"]*field-validation-error[^"]*"[^>]*>([^<]+)</span>',
        html_text,
        re.IGNORECASE,
    )
    return [e.strip() for e in errors if e.strip()]
