"""
Executive Placements ATS adapter.

ExecutivePlacements / JobPlacements one-click apply — no form filling or CV
upload required; profile and CV are already stored on the platform.

Apply flow (httpx, no browser):
  1. Check jobplacements.com/liHomeC.asp for a logout link — session active if found
  2. If no session: POST to executiveplacements.com/login2.asp with credentials
  3. GET job detail page to establish Referer context
  4. POST XHR to jobplacements.com/Apply_Job.asp → polls for applied= redirect

Credentials required (CredentialsStore):
  executive_placements_username
  executive_placements_password
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

import httpx

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import ApplicationResult, FilledForm, FormSpec

if TYPE_CHECKING:
    from envoy.credentials.store import CredentialsStore

logger = logging.getLogger("envoy.ats.executive_placements")

_TIMEOUT = 30.0
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_JOB_ID_RE = re.compile(r"jobID=(\d+)", re.IGNORECASE)


class ExecutivePlacementsATSAdapter(ATSAdapter):
    """ATS adapter for ExecutivePlacements / JobPlacements (one-click apply)."""

    can_auto_submit = True
    source_name = "executive_placements"

    def __init__(self, credentials_store: "CredentialsStore | None" = None) -> None:
        self._creds = credentials_store

    def detect(self, apply_url: str) -> bool:
        lower = apply_url.lower()
        return "executiveplacements.com" in lower or "jobplacements.com" in lower

    def get_form(self, job: dict) -> FormSpec:
        """Return an empty FormSpec — EP is a one-click apply platform."""
        return FormSpec(
            job_id=job.get("id", 0),
            ats_type="executive_placements",
            board_token=None,
            questions=[],
            content_type="none",
        )

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """One-click apply via EP/JobPlacements XHR POST.

        Returns ApplicationResult(success=False) on any non-fatal failure so the
        application falls back to awaiting_approval for manual submission.
        Raises ATSBlockedError only for definitive platform blocks.
        """
        if not self._creds:
            return ApplicationResult(
                success=False,
                notes="CredentialsStore not configured — cannot auto-submit EP",
            )

        username = self._creds.get("executive_placements_username")
        password = self._creds.get("executive_placements_password")
        if not username or not password:
            return ApplicationResult(
                success=False,
                notes="EP credentials not set — add executive_placements_username / password",
            )

        m = _JOB_ID_RE.search(job.get("apply_url", ""))
        if not m:
            return ApplicationResult(
                success=False,
                notes=f"Cannot extract jobID from apply_url: {job.get('apply_url')!r}",
            )
        job_id_val = m.group(1)

        headers = {
            "User-Agent": _USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        }

        try:
            with httpx.Client(
                follow_redirects=True,
                timeout=_TIMEOUT,
                headers=headers,
            ) as client:
                # Step 1 — Check for active session on jobplacements.com
                check = client.get("https://www.jobplacements.com/liHomeC.asp")
                session_active = "logout" in check.text.lower()

                if not session_active:
                    # Step 2 — Login via executiveplacements.com.
                    # The form requires all hidden fields (step, localtime, etc.)
                    # in addition to uid/password, otherwise the server rejects the POST.
                    from datetime import datetime as _dt
                    _localtime = _dt.now().strftime("%m/%d/%Y %H:%M:%S")
                    login_r = client.post(
                        "https://www.executiveplacements.com/login2.asp?jobid=",
                        data={
                            "step": "1",
                            "ref": "",
                            "myref": "",
                            "localtime": _localtime,
                            "jobID": "",
                            "page": "",
                            "uid": username,
                            "password": password,
                        },
                    )
                    if login_r.status_code not in (200, 302):
                        return ApplicationResult(
                            success=False,
                            notes=f"EP login failed: HTTP {login_r.status_code}",
                        )
                    # Check if still on login page (redirect back = bad credentials)
                    final_url = str(login_r.url).lower()
                    login_body = login_r.text.lower()
                    if "login" in final_url and "logout" not in login_body:
                        logger.debug(
                            "ExecutivePlacementsATSAdapter: login redirect stayed on login page: %s body_snippet=%r",
                            login_r.url,
                            login_r.text[:300],
                        )
                        return ApplicationResult(
                            success=False,
                            notes=f"EP login failed — redirected back to login page ({login_r.url})",
                        )
                    # Verify session: check both domains (cookies may be scoped to either)
                    ep_verify = client.get("https://www.executiveplacements.com/liHomeC.asp")
                    jp_verify = client.get("https://www.jobplacements.com/liHomeC.asp")
                    session_active = (
                        "logout" in ep_verify.text.lower()
                        or "logout" in jp_verify.text.lower()
                        or "logout" in login_body
                    )
                    if not session_active:
                        logger.debug(
                            "ExecutivePlacementsATSAdapter: session verify failed — "
                            "ep_url=%s jp_url=%s ep_snippet=%r jp_snippet=%r",
                            ep_verify.url,
                            jp_verify.url,
                            ep_verify.text[:200],
                            jp_verify.text[:200],
                        )
                        return ApplicationResult(
                            success=False,
                            notes="EP login did not establish a session",
                        )

                # Step 3 — Load job detail page (establishes Referer context)
                client.get(
                    f"https://www.jobplacements.com/Display_Job_Details_Full.asp"
                    f"?jobid={job_id_val}"
                )

                # Step 4 — One-click apply XHR POST
                apply_r = client.post(
                    "https://www.jobplacements.com/Apply_Job.asp",
                    data={"jobID": job_id_val},
                    headers={**headers, "X-Requested-With": "XMLHttpRequest"},
                )

                success = (
                    "applied=" in str(apply_r.url)
                    or "success" in apply_r.text.lower()
                    or apply_r.status_code == 200
                )

                if success:
                    logger.info(
                        "ExecutivePlacementsATSAdapter: submitted job_id=%s ep_job_id=%s",
                        job.get("id"),
                        job_id_val,
                        extra={"phase": "ats", "action": "submit", "ep_job_id": job_id_val},
                    )
                    return ApplicationResult(success=True)
                else:
                    return ApplicationResult(
                        success=False,
                        notes=f"EP apply returned HTTP {apply_r.status_code}: {apply_r.text[:200]}",
                    )

        except Exception as exc:
            logger.warning(
                "ExecutivePlacementsATSAdapter.submit: error for job_id=%s: %s",
                job.get("id"),
                exc,
                extra={"phase": "ats", "action": "submit_error"},
                exc_info=True,
            )
            return ApplicationResult(success=False, notes=str(exc))
