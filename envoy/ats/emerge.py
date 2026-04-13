"""
e-Merge IT Recruitment ATS adapter.

Both get_form() and submit() use plain httpx — no browser or Playwright required.

get_form():
  Fetches the job detail page via httpx and extracts the three CF7 hidden fields
  (_wpcf7, _wpcf7_container_post, _wpcf7_unit_tag) stored as JSON in board_token.
  Returns an empty FormSpec (no screening questions on e-Merge).

submit():
  Posts to the CF7 REST API endpoint:
    POST /wp-json/contact-form-7/v1/contact-forms/{form_id}/feedback
  Fields: candidate name/email/phone, cover letter, CV file upload, reCAPTCHA v2 token.
  reCAPTCHA v2 token solved via 2captcha NoCaptchaTaskProxyless (requires
  twocaptcha_api_key in CredentialsStore — raises ATSBlockedError if missing).
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import TYPE_CHECKING, Any

import httpx
from bs4 import BeautifulSoup

from envoy.ats.base import ATSAdapter, ATSBlockedError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec
from envoy.captcha.solver import CaptchaSolver, CaptchaSolverError

if TYPE_CHECKING:
    from envoy.config import AppConfig
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.ats.emerge")

_CF7_API_BASE = "https://e-merge.co.za/wp-json/contact-form-7/v1/contact-forms"
_RECAPTCHA_SITEKEY = "6LdcEqQcAAAAAOZbbwtsnYMibLhnuDwJRgdbymU_"
_CF7_VERSION = "5.6.3"
_CF7_LOCALE = "en_US"

_TIMEOUT = 30.0
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class EmergeATSAdapter(ATSAdapter):
    """ATS adapter for e-Merge IT Recruitment (WordPress + CF7 REST API)."""

    can_auto_submit = True
    source_name = "emerge"

    def __init__(
        self,
        config: "AppConfig | None" = None,
        db: "DatabaseTracker | None" = None,
    ) -> None:
        self._config = config
        self._db = db

    def detect(self, apply_url: str) -> bool:
        return "e-merge.co.za" in apply_url

    def get_form(self, job: dict) -> FormSpec:
        """Extract CF7 hidden-field metadata from the job page via httpx.

        Returns an empty FormSpec — CF7 has no screening questions.
        board_token carries the CF7 metadata needed at submit time.
        """
        apply_url = job.get("apply_url", "")
        job_id = job.get("id", 0)

        board_token = self._extract_cf7_metadata(apply_url)

        return FormSpec(
            job_id=job_id,
            ats_type="emerge",
            board_token=board_token,
            questions=[],
        )

    def submit(self, job: dict, filled: FilledForm) -> ApplicationResult:
        """Submit the application via the CF7 REST API.

        Raises ATSBlockedError if the reCAPTCHA token is rejected or if
        twocaptcha_api_key is not configured.
        """
        apply_url = job.get("apply_url", "")

        # Parse CF7 metadata from board_token
        board_token_str = (
            filled.form_spec.board_token
            if filled.form_spec
            else job.get("board_token")
        )
        if not board_token_str:
            return ApplicationResult(
                success=False, notes="No CF7 metadata in board_token — re-run get_form()"
            )

        try:
            meta = json.loads(board_token_str)
        except (json.JSONDecodeError, TypeError) as exc:
            return ApplicationResult(success=False, notes=f"Invalid board_token JSON: {exc}")

        form_id = meta.get("wpcf7_id")
        container_post = meta.get("container_post")
        unit_tag = meta.get("unit_tag") or ""

        if not form_id or not container_post:
            return ApplicationResult(
                success=False,
                notes=f"Missing CF7 form_id or container_post in board_token: {meta}",
            )

        # Load candidate profile for name/email/phone
        name = email = phone = ""
        if self._db:
            try:
                from envoy.candidate.profile import load_profile
                profile = load_profile(self._db)
                if profile:
                    name = f"{profile.first_name} {profile.last_name}".strip()
                    email = profile.email or ""
                    phone = profile.phone or ""
            except Exception as exc:
                logger.warning(
                    "e-Merge submit: could not load candidate profile: %s", exc,
                    extra={"phase": "ats", "action": "profile_load_error"},
                )

        # CV file
        resume_path = filled.resume_path or ""
        if not resume_path or not Path(resume_path).exists():
            return ApplicationResult(
                success=False, notes=f"CV file not found: {resume_path!r}"
            )

        cover_letter = filled.cover_letter or ""

        # Solve reCAPTCHA v2 via 2captcha NoCaptchaTaskProxyless
        try:
            solver = CaptchaSolver()
            token = solver.solve_recaptcha_v2(apply_url, _RECAPTCHA_SITEKEY)
        except CaptchaSolverError as exc:
            raise ATSBlockedError(f"e-Merge: reCAPTCHA v2 solve failed — {exc}") from exc

        # POST multipart/form-data to CF7 REST endpoint
        endpoint = f"{_CF7_API_BASE}/{form_id}/feedback"
        logger.info(
            "e-Merge: submitting to %s (form_id=%s, post=%s)",
            endpoint, form_id, container_post,
            extra={"phase": "ats", "action": "submit_start"},
        )

        try:
            with open(resume_path, "rb") as cv_file:
                cv_bytes = cv_file.read()

            cv_filename = Path(resume_path).name or "cv.pdf"
            if filled.attachment_filename:
                cv_filename = filled.attachment_filename

            fields: list[tuple[str, Any]] = [
                ("_wpcf7",                 str(form_id)),
                ("_wpcf7_version",         _CF7_VERSION),
                ("_wpcf7_locale",          _CF7_LOCALE),
                ("_wpcf7_unit_tag",        unit_tag),
                ("_wpcf7_container_post",  str(container_post)),
                ("Name",                   name),
                ("Email",                  email),
                ("Telephone",              phone),
                ("Commments",              cover_letter),  # double-m: actual field name on site
                ("g-recaptcha-response",   token),
            ]

            # httpx multipart: files for binary, data for text
            data = {k: v for k, v in fields}
            files = {"CV-Aug2021": (cv_filename, cv_bytes, "application/pdf")}

            with httpx.Client(timeout=_TIMEOUT) as client:
                resp = client.post(
                    endpoint,
                    data=data,
                    files=files,
                    headers={"User-Agent": _USER_AGENT, "Referer": apply_url},
                    follow_redirects=True,
                )

        except httpx.RequestError as exc:
            raise ATSBlockedError(f"e-Merge: network error during submit — {exc}") from exc

        if resp.status_code >= 500:
            raise ATSBlockedError(
                f"e-Merge: server error {resp.status_code} on CF7 submit"
            )

        try:
            data_resp = resp.json()
        except Exception:
            return ApplicationResult(
                success=False,
                notes=f"Non-JSON CF7 response (HTTP {resp.status_code}): {resp.text[:300]}",
            )

        status = data_resp.get("status")
        logger.info(
            "e-Merge CF7 response: status=%r form_id=%s",
            status, form_id,
            extra={"phase": "ats", "action": "submit_response", "cf7_status": status},
        )

        if status == "mail_sent":
            return ApplicationResult(success=True, adapter="emerge")
        elif status == "spam":
            raise ATSBlockedError(
                "e-Merge: CF7 rejected submission as spam (reCAPTCHA token invalid)"
            )
        else:
            invalid = data_resp.get("invalid_fields", [])
            return ApplicationResult(
                success=False,
                notes=f"CF7 {status}: {invalid}",
            )

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _extract_cf7_metadata(self, apply_url: str) -> str | None:
        """Fetch the job detail page and extract CF7 hidden field values.

        Returns JSON string with wpcf7_id, container_post, unit_tag, or None.
        """
        if not apply_url:
            return None
        try:
            resp = httpx.get(
                apply_url,
                headers={"User-Agent": _USER_AGENT, "Referer": "https://e-merge.co.za"},
                timeout=_TIMEOUT,
                follow_redirects=True,
            )
            resp.raise_for_status()
        except httpx.RequestError as exc:
            logger.warning(
                "e-Merge get_form: request error fetching %s: %s",
                apply_url, exc,
                extra={"phase": "ats", "action": "get_form_error"},
            )
            return None
        except httpx.HTTPStatusError as exc:
            logger.warning(
                "e-Merge get_form: HTTP %d fetching %s",
                exc.response.status_code, apply_url,
                extra={"phase": "ats", "action": "get_form_error"},
            )
            return None

        soup = BeautifulSoup(resp.text, "html.parser")

        def _val(name: str) -> str | None:
            el = soup.select_one(f'input[name="{name}"]')
            return el["value"].strip() if el and el.get("value") else None

        wpcf7_id = _val("_wpcf7")
        container_post = _val("_wpcf7_container_post")
        unit_tag = _val("_wpcf7_unit_tag")

        if not container_post:
            logger.warning(
                "e-Merge get_form: CF7 hidden fields not found on %s",
                apply_url,
                extra={"phase": "ats", "action": "cf7_fields_missing"},
            )
            return None

        return json.dumps({
            "wpcf7_id": wpcf7_id,
            "container_post": container_post,
            "unit_tag": unit_tag,
        })
