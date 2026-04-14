"""
Hire Resolve ATS adapter — Simplify HR platform.

Fetches the Hire Resolve / Simplify HR apply form and returns a FormSpec with
standard application fields (name, email, phone, gender, nationality, work eligibility).
Apply page is at hireresolve.simplify.hr.

Credentials: none required — public apply form.
"""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSMaintenanceError
from envoy.ats.schemas import (
    ApplicationResult,
    FilledForm,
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

    can_auto_submit = True
    source_name = "hire_resolve"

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

        if resp.status_code == 503 or _is_maintenance_page(resp):
            raise ATSMaintenanceError(
                f"HireResolve: platform is under maintenance "
                f"(HTTP {resp.status_code}, URL: {apply_page_url!r})"
            )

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
        """Submit a Hire Resolve application via three-step httpx flow.

        Step 1: GET apply page → CSRF token + session cookie
        Step 2: POST CV to /File/UploadCv → fileId
        Step 3: POST application form with all fields
        """
        code = _extract_vacancy_code(job.get("apply_url", ""))
        if not code:
            return ApplicationResult(
                success=False,
                notes=f"Cannot extract vacancy code from apply_url: {job.get('apply_url')!r}",
            )

        apply_page_url = f"{_SIMPLIFY_BASE}/Vacancy/Apply/{code}"
        resume_path = filled_form.resume_path

        if not resume_path or not Path(resume_path).exists():
            return ApplicationResult(
                success=False,
                notes="No resume: resume_path is missing or file does not exist",
                adapter="hire_resolve",
            )

        answers = {a.name: str(a.value) for a in filled_form.answers}
        _headers = {"User-Agent": _USER_AGENT}

        try:
            # Step 1 — GET apply page, extract CSRF token + session cookie
            r = httpx.get(
                apply_page_url,
                headers=_headers,
                timeout=_TIMEOUT,
                follow_redirects=True,
            )
            if r.status_code == 503 or _is_maintenance_page(r):
                raise ATSMaintenanceError(
                    f"HireResolve: platform is under maintenance during submit "
                    f"(HTTP {r.status_code}, URL: {apply_page_url!r})"
                )
            if r.status_code != 200:
                return ApplicationResult(
                    success=False,
                    notes=f"GET {apply_page_url} returned {r.status_code}",
                )

            csrf_value = _extract_csrf_token(r.text) or ""
            session_cookies = dict(r.cookies)

            # Step 2 — Upload CV
            with open(resume_path, "rb") as fh:
                upload_r = httpx.post(
                    f"{_SIMPLIFY_BASE}/File/UploadCv",
                    files={"file": (Path(resume_path).name, fh, "application/pdf")},
                    headers=_headers,
                    cookies=session_cookies,
                    timeout=_TIMEOUT,
                    follow_redirects=True,
                )

            if upload_r.status_code != 200:
                return ApplicationResult(
                    success=False,
                    notes=f"CV upload failed: HTTP {upload_r.status_code}",
                )

            try:
                file_id = upload_r.json().get("fileId")
            except Exception:
                return ApplicationResult(
                    success=False,
                    notes=f"CV upload response not JSON: {upload_r.text[:200]}",
                )

            if not file_id:
                return ApplicationResult(
                    success=False,
                    notes=f"CV upload returned no fileId: {upload_r.text[:200]}",
                )

            # Step 3 — POST application form
            payload = {
                "__RequestVerificationToken":          csrf_value,
                "ApplicationForm.FirstName":           answers.get("ApplicationForm.FirstName", ""),
                "ApplicationForm.LastName":            answers.get("ApplicationForm.LastName", ""),
                "ApplicationForm.Email":               answers.get("ApplicationForm.Email", ""),
                "ApplicationForm.Phone":               answers.get("ApplicationForm.Phone", ""),
                "ApplicationForm.GenderId":            _resolve_gender(answers.get("ApplicationForm.GenderId", "1")),
                "ApplicationForm.NationalityId":       _resolve_nationality(answers.get("ApplicationForm.NationalityId", "")),
                "ApplicationForm.WorkEligibilityId":   _resolve_work_eligibility(answers.get("ApplicationForm.WorkEligibilityId", "")),
                "ApplicationForm.UploadedCvFileId":    str(file_id),
                "ApplicationForm.AcceptTermsConditions": "true",
            }

            submit_r = httpx.post(
                apply_page_url,
                data=payload,
                headers=_headers,
                cookies=session_cookies,
                timeout=_TIMEOUT,
                follow_redirects=True,
            )

            success = _is_success_response(submit_r)

            if success:
                logger.info(
                    "HireResolveATSAdapter: submitted job_id=%s code=%s",
                    job.get("id"),
                    code,
                    extra={"phase": "ats", "action": "submit", "code": code},
                )
                return ApplicationResult(
                    success=True,
                    external_id=code,
                    adapter="hire_resolve",
                )
            else:
                return ApplicationResult(
                    success=False,
                    notes=f"Unexpected submit response: HTTP {submit_r.status_code}",
                    adapter="hire_resolve",
                )

        except ATSBlockedError:
            raise
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise ATSBlockedError(f"HireResolve: network error during submit: {exc}") from exc
        except Exception as exc:
            logger.warning(
                "HireResolveATSAdapter.submit: unexpected error: %s",
                exc,
                extra={"phase": "ats", "action": "submit_error"},
                exc_info=True,
            )
            return ApplicationResult(success=False, notes=str(exc))


# ── Helpers ───────────────────────────────────────────────────────────────────


def _extract_csrf_token(html: str) -> str | None:
    """Extract the __RequestVerificationToken value from an HTML page.

    Returns None if the token input is not present.
    """
    soup = BeautifulSoup(html, "html.parser")
    el = soup.find("input", {"name": "__RequestVerificationToken"})
    return el["value"] if el else None


def _resolve_gender(value: str) -> str:
    """Map a gender answer string to the Simplify HR GenderId numeric value.

    Returns "" for unrecognised / prefer-not-to-say values.
    """
    v = value.strip().lower()
    if v in ("male", "m", "1"):
        return "1"
    if v in ("female", "f", "2"):
        return "2"
    return ""


def _resolve_nationality(value: str) -> str:
    """Map a nationality answer to the Simplify HR NationalityId numeric value.

    South Africa is the default (id=1).  Numeric strings pass through unchanged.
    """
    v = value.strip()
    if not v or v.lower() in ("south africa", "south african", "za"):
        return "1"
    # Numeric string → pass through as-is (support other country IDs)
    if v.isdigit():
        return v
    return "1"


def _resolve_work_eligibility(value: str) -> str:
    """Map a work eligibility answer to the Simplify HR WorkEligibilityId.

    1 = citizen / permanent resident (default)
    2 = work visa
    3 = requires sponsorship
    """
    v = value.strip().lower()
    if v in ("3",) or any(k in v for k in ("sponsor", "sponsorship")):
        return "3"
    if v in ("2",) or any(k in v for k in ("visa", "work permit")):
        return "2"
    # Default: citizen / permanent resident
    return "1"


def _is_success_response(resp) -> bool:
    """Return True if the submit response indicates a successful application."""
    return (
        "ApplicationSuccess" in str(resp.url)
        or "application has been submitted" in resp.text.lower()
        or "successfully" in resp.text.lower()
    )


_MAINTENANCE_PHRASES = (
    "under maintenance",
    "planned maintenance",
    "site maintenance",
    "temporarily unavailable",
    "be back soon",
    "back shortly",
    "down for maintenance",
    "scheduled maintenance",
)


def _is_maintenance_page(resp: httpx.Response) -> bool:
    """Return True if the response body looks like a maintenance / downtime page.

    Guard: full-length pages (> 10 KB) are never maintenance splash pages.
    "site maintenance" is a substring of "website maintenance" which appears
    in HireResolve's T&C boilerplate (~42 KB), causing a false positive
    without this length check.
    """
    if len(resp.content) > 10_000:
        return False
    body = resp.text.lower()
    return any(phrase in body for phrase in _MAINTENANCE_PHRASES)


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


