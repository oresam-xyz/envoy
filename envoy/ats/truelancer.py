"""
Truelancer ATS adapter — auto-submit via REST API.

Auth: JWT Bearer token stored as ``truelancer_jwt_token`` in CredentialsStore.
Extract from the ``token`` cookie after logging into truelancer.com:
  DevTools → Application → Cookies → https://www.truelancer.com → ``token``

Submit API: POST https://api.truelancer.com/api/v1/proposal/save
  Content-Type: application/json; charset=UTF-8
  Authorization: Bearer {jwt}
  Body: {
    "proposal": {
      "job_id": int, "job_currency": str, "item": 21,
      "details": str, "deposit_amount": float, "total_amount": float,
      "working_hours": int, "hourly_rate": float,
      "featured": false, "sponsored": false, "notify_freelancer": false, "files": ""
    },
    "attachments": []
  }

Payload field names confirmed via live browser interception (April 2026).
``item=21`` appears to be a fixed project-type constant.

Credits: Truelancer free accounts have a monthly bid limit tracked in
``platform_bid_budgets`` (platform="truelancer"). The orchestrator checks and
decrements the budget around ``awaiting_approval``. ``submit()`` soft-fails
(success=False) if the server rejects due to exhausted credits — the application
stays at ``awaiting_approval`` for manual fallback.
"""

from __future__ import annotations

import json
import logging
import math

import httpx

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormQuestion, FormSpec
from envoy.credentials.store import CredentialsStore

logger = logging.getLogger("envoy.ats.truelancer")

_SUBMIT_URL = "https://api.truelancer.com/api/v1/proposal/save"
_TIMEOUT = 20.0
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_ITEM_TYPE = 21  # fixed project-type constant observed in all form submissions
_MIN_DEPOSIT = 200.0  # Truelancer enforces a minimum deposit of $200
_DEPOSIT_RATIO = 0.30  # aim for 30% upfront; clamped to _MIN_DEPOSIT floor

# Keywords in error messages that indicate credits/bid-limit exhaustion.
_CREDITS_KEYWORDS = ("credit", "proposal limit", "bid limit", "insufficient", "exhausted")


class TruelancerATSAdapter(ATSAdapter):
    """Adapter for Truelancer.com project listings."""

    can_auto_submit = True
    source_name = "truelancer"

    def detect(self, apply_url: str) -> bool:
        return "truelancer.com/freelance-project/" in (apply_url or "")

    def get_form(self, job: dict) -> FormSpec:
        token = json.dumps({
            "project_id": job.get("id"),
            "budget_min": job.get("salary_min"),
            "budget_max": job.get("salary_max"),
            "currency": job.get("salary_currency") or "USD",
        })
        return FormSpec(
            job_id=int(job.get("id", 0)),
            ats_type="truelancer",
            board_token=token,
            content_type="proposal",
            questions=[
                FormQuestion(
                    name="details",
                    label="Proposal (cover letter)",
                    field_type="textarea",
                    required=True,
                ),
                FormQuestion(
                    name="hourly_rate",
                    label="Hourly rate (project currency)",
                    field_type="input_text",
                    required=False,
                ),
                FormQuestion(
                    name="working_hours",
                    label="Estimated hours",
                    field_type="input_text",
                    required=False,
                ),
            ],
        )

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        # 1. Parse project_id
        external_id = job.get("external_id") or ""
        project_id_str = external_id.removeprefix("truelancer_")
        if not project_id_str.isdigit():
            return ApplicationResult(
                success=False,
                notes=f"Cannot parse project_id from external_id {external_id!r}",
                adapter="truelancer",
            )
        project_id = int(project_id_str)

        # 2. Load JWT
        jwt = CredentialsStore().get("truelancer_jwt_token")
        if not jwt:
            raise ATSSessionExpiredError(
                "truelancer",
                "truelancer_jwt_token not set — extract the 'token' cookie from "
                "a logged-in truelancer.com session and store via CredentialsStore",
            )

        # 3. Extract proposal text
        answers = {a.name: a.value for a in filled_form.answers}
        details = str(answers.get("details") or "").strip()
        if not details:
            return ApplicationResult(
                success=False,
                notes="Truelancer: details (proposal text) is empty — cannot submit",
                adapter="truelancer",
            )

        # 4. Compute budget figures from board_token + LLM answers
        try:
            ctx: dict = json.loads(filled_form.form_spec.board_token or "{}") or {}
        except (json.JSONDecodeError, AttributeError):
            ctx = {}
        currency = ctx.get("currency") or "USD"
        b_max = ctx.get("budget_max")
        b_min = ctx.get("budget_min")

        # Hourly rate: prefer LLM answer, fall back to budget range
        hourly_rate: float = 25.0
        hr_str = str(answers.get("hourly_rate") or "").strip()
        if hr_str:
            try:
                hourly_rate = float(hr_str)
            except (ValueError, TypeError):
                pass
        else:
            try:
                if b_max is not None:
                    hourly_rate = float(b_max)
                elif b_min is not None:
                    hourly_rate = float(b_min)
            except (ValueError, TypeError):
                pass

        # Working hours: prefer LLM answer, default 20
        working_hours: int = 20
        wh_str = str(answers.get("working_hours") or "").strip()
        if wh_str:
            try:
                working_hours = max(1, int(wh_str))
            except (ValueError, TypeError):
                pass

        total_amount = round(hourly_rate * working_hours, 2)
        deposit_amount = max(_MIN_DEPOSIT, math.ceil(total_amount * _DEPOSIT_RATIO))

        # 5. Build payload matching the confirmed browser form structure
        payload = {
            "proposal": {
                "job_id": project_id,
                "job_currency": currency,
                "item": _ITEM_TYPE,
                "details": details,
                "deposit_amount": deposit_amount,
                "total_amount": total_amount,
                "working_hours": working_hours,
                "hourly_rate": hourly_rate,
                "featured": False,
                "sponsored": False,
                "notify_freelancer": False,
                "files": "",
            },
            "attachments": [],
        }
        headers = {
            "Authorization": f"Bearer {jwt}",
            "Content-Type": "application/json; charset=UTF-8",
            "Accept": "application/json",
            "User-Agent": _USER_AGENT,
            "Origin": "https://www.truelancer.com",
            "Referer": job.get("apply_url") or "https://www.truelancer.com/",
        }
        logger.info(
            "Truelancer bid: project_id=%s hourly=%.2f hours=%d total=%.2f deposit=%.2f",
            project_id, hourly_rate, working_hours, total_amount, deposit_amount,
        )

        # 6. POST
        try:
            resp = httpx.post(
                _SUBMIT_URL,
                json=payload,
                headers=headers,
                timeout=_TIMEOUT,
                follow_redirects=False,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise ATSBlockedError(f"Truelancer network error during submit: {exc}") from exc

        status = resp.status_code

        if status == 401:
            raise ATSSessionExpiredError(
                "truelancer",
                "Truelancer JWT expired — refresh truelancer_jwt_token",
            )

        if status == 429:
            raise ATSBlockedError("Truelancer rate-limited (HTTP 429)")

        if status >= 500:
            raise ATSBlockedError(f"Truelancer server error HTTP {status}")

        # 7. Parse body (200, 400, 422 all return JSON)
        try:
            data = resp.json()
        except Exception:
            return ApplicationResult(
                success=False,
                notes=f"Truelancer: non-JSON response HTTP {status}",
                adapter="truelancer",
            )

        if status in (400, 422):
            body_preview = json.dumps(data)[:300]
            logger.warning(
                "Truelancer bid validation error (HTTP %d): %s (project_id=%s)",
                status, body_preview, project_id,
            )
            return ApplicationResult(
                success=False,
                notes=f"validation: {body_preview}",
                adapter="truelancer",
            )

        # status=1 → success; status=0 → soft failure with message
        api_status = data.get("status")
        message = str(data.get("message") or "")

        if api_status == 1 or api_status == "1":
            proposal_id = str(
                data.get("proposal_id") or data.get("workstream_id") or data.get("id") or ""
            ) or None
            logger.info(
                "Truelancer bid submitted: project_id=%s proposal_id=%s",
                project_id, proposal_id,
            )
            return ApplicationResult(
                success=True,
                external_id=proposal_id,
                adapter="truelancer",
            )

        # status=0 — check if it's a credits/limit error
        lower_msg = message.lower()
        if any(kw in lower_msg for kw in _CREDITS_KEYWORDS):
            logger.warning(
                "Truelancer bid: credits exhausted for project_id=%s — %s",
                project_id, message[:200],
            )
            return ApplicationResult(
                success=False,
                notes=f"credits_exhausted: {message[:200]}",
                adapter="truelancer",
            )

        logger.warning(
            "Truelancer bid API status=0: %s (project_id=%s, HTTP %d)",
            message[:200], project_id, status,
        )
        return ApplicationResult(
            success=False,
            notes=message[:300] or f"API status=0 HTTP {status}",
            adapter="truelancer",
        )
