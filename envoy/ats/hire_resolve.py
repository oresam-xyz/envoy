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
from urllib.parse import urlparse, urlencode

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
    FormQuestion(
        name="ApplicationForm.SaIdNumber",
        label="SA ID Number",
        field_type="input_text",
        required=False,  # required for SA citizens; optional for non-citizens with passport
    ),
    FormQuestion(
        name="ApplicationForm.Ethnicity",
        label="Ethnicity",
        field_type="multi_value_single_select",
        required=False,
        options=[
            QuestionOption(label="African", value="1"),
            QuestionOption(label="Coloured", value="2"),
            QuestionOption(label="Indian/Asian", value="3"),
            QuestionOption(label="White", value="4"),
        ],
    ),
    FormQuestion(
        name="ApplicationForm.ExperienceSummary",
        label="Experience Summary",
        field_type="input_textarea",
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

        if "apply for" not in resp.text.lower() or "applicationform" not in resp.text.lower():
            # Likely expired or redirected to home page (home page contains "apply for"
            # in generic content but lacks the ApplicationForm element)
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

        Step 1: GET apply page → CSRF token + session cookie + form structure
        Step 2: POST CV to /File/UploadCv (with CSRF header) → fileId + fileName
        Step 3: POST application form with all fields (standard + hidden + custom)

        All three steps share one httpx.Client so cookies are maintained.
        The upload requires the RequestVerificationToken request header (ASP.NET
        anti-forgery).  The submit requires ApplicationForm.CvTempFileName (the
        original filename returned by the upload endpoint) in addition to the
        fileId.  Custom Yes/No questions embedded in the form are extracted and
        answered "Yes" by default.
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

        try:
            with httpx.Client(
                headers={"User-Agent": _USER_AGENT},
                timeout=_TIMEOUT,
                follow_redirects=True,
            ) as client:
                # Step 1 — GET apply page, extract CSRF token + hidden form fields
                r = client.get(apply_page_url)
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

                # Step 2 — Upload CV (CSRF header required by ASP.NET anti-forgery)
                with open(resume_path, "rb") as fh:
                    upload_r = client.post(
                        f"{_SIMPLIFY_BASE}/File/UploadCv",
                        files={"file": (Path(resume_path).name, fh, "application/pdf")},
                        headers={"RequestVerificationToken": csrf_value},
                    )

                if upload_r.status_code != 200:
                    return ApplicationResult(
                        success=False,
                        notes=f"CV upload failed: HTTP {upload_r.status_code}",
                    )

                try:
                    upload_data = upload_r.json()
                    file_id = upload_data.get("fileId")
                    file_name = upload_data.get("fileName", Path(resume_path).name)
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

                # Step 3 — Build payload from form HTML + standard answers
                # Start with hidden fields extracted from the page (preserves
                # custom question IDs, option IDs, and other server-side values).
                payload = _build_form_payload(
                    html=r.text,
                    answers=answers,
                    csrf_value=csrf_value,
                    file_id=str(file_id),
                    file_name=file_name,
                    cover_letter=filled_form.cover_letter or "",
                )

                # httpx 0.28+ does not accept a list of tuples for `data`;
                # encode manually so duplicate field names (Options.Index, etc.)
                # are preserved correctly in the request body.
                submit_r = client.post(
                    apply_page_url,
                    content=urlencode(payload).encode(),
                    headers={"Content-Type": "application/x-www-form-urlencoded"},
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


def _resolve_ethnicity(value: str) -> str:
    """Map a profile ethnicity label or HireResolve option ID to the correct option value.

    HireResolve options: 1=African, 2=Coloured, 3=Indian/Asian, 4=White.
    Returns empty string if the value cannot be mapped (leaves select blank).
    """
    v = (value or "").strip().lower()
    if v in ("1", "2", "3", "4"):
        return v
    _map = {
        "african": "1",
        "coloured": "2",
        "indian": "3",
        "asian": "3",
        "white": "4",
    }
    for key, code in _map.items():
        if key in v:
            return code
    return ""  # unknown / "Prefer not to say" → leave blank


def _build_form_payload(
    html: str,
    answers: dict,
    csrf_value: str,
    file_id: str,
    file_name: str,
    cover_letter: str = "",
) -> list[tuple[str, str]]:
    """Build the multipart form payload for a Simplify HR apply submission.

    Returns a list of (name, value) tuples (not a dict) so that duplicate
    field names — e.g. multiple ``Options.Index`` hidden inputs — are
    preserved exactly as the browser would send them.

    Strategy:
    1. Walk every hidden input in the form and carry its value through
       unchanged (preserves question IDs, option IDs, etc.).
    2. Override / fill standard application fields from ``answers``.
    3. For radio-button custom questions (``[N].Answer``), default to "Yes".
    4. Always include the terms checkbox and the uploaded CV file ID + name.
    """
    soup = BeautifulSoup(html, "html.parser")

    # The page has two forms: form[0] is __AjaxAntiForgeryForm (just CSRF),
    # form[1] is the actual application form.  Use the form that has the most
    # fields (i.e. the application form), not the anti-forgery helper form.
    all_forms = soup.find_all("form")
    form = max(all_forms, key=lambda f: len(f.find_all(["input", "select", "textarea"])), default=None)
    fields: list[tuple[str, str]] = []

    if form:
        for inp in form.find_all("input"):
            name = inp.get("name")
            if not name:
                continue
            itype = (inp.get("type") or "text").lower()
            if itype == "hidden":
                fields.append((name, inp.get("value", "")))
            elif itype == "radio":
                # Custom Yes/No questions — answer "Yes" by default
                if name.endswith(".Answer") and inp.get("value", "").lower() == "yes":
                    fields.append((name, "Yes"))
            elif itype in ("text", "email", "tel", "number"):
                # Text fields default to empty; overridden later by answers
                fields.append((name, inp.get("value", "")))
        for sel in form.find_all("select"):
            name = sel.get("name")
            if not name:
                continue
            # Default to empty (no selection); overridden later by answers
            fields.append((name, ""))
        for ta in form.find_all("textarea"):
            name = ta.get("name")
            if not name:
                continue
            fields.append((name, ta.string or ""))
            # file inputs are handled separately; checkboxes handled below

    # Override / fill standard fields
    def _set(field_name: str, value: str) -> None:
        """Replace any existing entry for field_name, or append if absent."""
        nonlocal fields
        fields = [(n, v) for n, v in fields if n != field_name]
        fields.append((field_name, value))

    _set("__RequestVerificationToken", csrf_value)
    _set("ApplicationForm.FirstName",  answers.get("ApplicationForm.FirstName", ""))
    _set("ApplicationForm.LastName",   answers.get("ApplicationForm.LastName", ""))
    _set("ApplicationForm.Email",      answers.get("ApplicationForm.Email", ""))
    _set("ApplicationForm.Phone",      answers.get("ApplicationForm.Phone", ""))
    _set("ApplicationForm.GenderId",   _resolve_gender(answers.get("ApplicationForm.GenderId", "1")))

    # NationalityId, WorkEligibilityId and CountryId are optional (not always on every form)
    if any(n == "ApplicationForm.NationalityId" for n, _ in fields) or answers.get("ApplicationForm.NationalityId"):
        _set("ApplicationForm.NationalityId", _resolve_nationality(answers.get("ApplicationForm.NationalityId", "")))
    if any(n == "ApplicationForm.WorkEligibilityId" for n, _ in fields) or answers.get("ApplicationForm.WorkEligibilityId"):
        _set("ApplicationForm.WorkEligibilityId", _resolve_work_eligibility(answers.get("ApplicationForm.WorkEligibilityId", "")))
    if any(n == "ApplicationForm.CountryId" for n, _ in fields):
        _set("ApplicationForm.CountryId", "1")  # 1 = South Africa

    _set("ApplicationForm.UploadedCvFileId", file_id)
    _set("ApplicationForm.CvTempFileName",   file_name)
    _set("ApplicationForm.AcceptTermsConditions", "true")
    _set("ApplicationForm.SaIdNumber", answers.get("ApplicationForm.SaIdNumber", ""))
    _set("ApplicationForm.Ethnicity", _resolve_ethnicity(answers.get("ApplicationForm.Ethnicity", "")))
    # ExperienceSummary: use the explicitly resolved answer, or fall back to the cover letter
    _set(
        "ApplicationForm.ExperienceSummary",
        answers.get("ApplicationForm.ExperienceSummary") or cover_letter,
    )
    # Address fields (Province/State, City, Post Code) — present on some forms
    if any(n == "ApplicationForm.Address2" for n, _ in fields):
        _set("ApplicationForm.Address2", answers.get("ApplicationForm.Address2") or "Western Cape")
    if any(n == "ApplicationForm.CityName" for n, _ in fields):
        _set("ApplicationForm.CityName", answers.get("ApplicationForm.CityName") or "Cape Town")
    if any(n == "ApplicationForm.Address3" for n, _ in fields):
        _set("ApplicationForm.Address3", answers.get("ApplicationForm.Address3") or "8001")

    # Custom open-text questions ([N].Answer where type=text) — use cover letter as fallback
    # so the required field is not left blank. The radio-button "Yes" path is already
    # handled by the form-walker above; this handles the text-input variant.
    for i in range(10):
        key = f"[{i}].Answer"
        if any(n == key for n, _ in fields):
            existing = next((v for n, v in fields if n == key), "")
            if not existing.strip():
                _set(key, cover_letter[:500] if cover_letter else "N/A")

    return fields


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
    """Return True if the submit response indicates a successful application.

    Treats "already applied" as success — the application exists on the server
    regardless of whether this was the first or a duplicate submission.
    """
    url_str = str(resp.url).lower()
    body = resp.text.lower()
    return (
        "applicationsuccess" in url_str
        or "applied=true" in url_str
        or "application has been submitted" in body
        or "successfully" in body
        or "already applied for this job" in body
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


