"""
Freelancer.com ATS adapter — auto-submit via REST API.

Auth note
---------
The bids endpoint requires a ``freelancer-auth-v2`` request header in addition
to cookies.  The header value is constructed from credentials already stored:

    freelancer-auth-v2 = f"{user_id};{urllib.parse.unquote(auth_hash)}"

where ``auth_hash`` is the ``GETAFREE_AUTH_HASH_V2`` cookie value (URL-encoded
base64 HMAC stored as ``freelancer_auth_hash`` in CredentialsStore).
No separate OAuth flow is required — the HMAC is derived from the session.

Bidding costs Connects (a limited paid credit). The orchestrator tracks the
budget in ``platform_bid_budgets`` and decrements it when a job reaches
``awaiting_approval`` — this adapter must NOT touch the budget.

Flow:
  get_form()  → returns FormSpec with proposal_text / bid_amount / period_days.
                Stores pricing context (recommended_bid, budget range, currency)
                in board_token for submit() to use without re-fetching.
  submit()    → POSTs to POST /api/projects/0.1/bids/ using session cookies
                (freelancer_auth_hash + freelancer_xsrf_token from CredentialsStore).
                Returns ApplicationResult(success=False) on recoverable failure so
                the application stays at awaiting_approval for manual fallback.
                Raises ATSSessionExpiredError / ATSBlockedError on hard failures.

The heavy eligibility filtering (bid_count, pf_only, qualified, project_status)
is done by ApplicationRunner._refresh_freelancer() + saturation check BEFORE
get_form() is called, so no LLM tokens are spent on ineligible projects.
"""

from __future__ import annotations

import json
import logging
import urllib.parse

import httpx

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormQuestion, FormSpec

logger = logging.getLogger("envoy.ats.freelancer")

_BID_URL = "https://www.freelancer.com/api/projects/0.1/bids/"
_TIMEOUT = 20.0
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


class FreelancerATSAdapter(ATSAdapter):
    """Adapter for Freelancer.com project listings."""

    can_auto_submit = True
    source_name = "freelancer"

    def detect(self, apply_url: str) -> bool:
        return "freelancer.com/projects/" in (apply_url or "")

    def get_form(self, job: dict) -> FormSpec:
        raw: dict = json.loads(job.get("raw_json") or "{}") or {}
        board_token = json.dumps({
            "recommended_bid": raw.get("recommended_bid"),
            "budget_min": job.get("salary_min"),
            "budget_max": job.get("salary_max"),
            "currency": job.get("salary_currency") or "USD",
        })
        return FormSpec(
            job_id=int(job.get("id", 0)),
            ats_type="freelancer",
            board_token=board_token,
            content_type="proposal",
            questions=[
                FormQuestion(
                    name="proposal_text",
                    label="Proposal (cover letter)",
                    field_type="textarea",
                    required=True,
                ),
                # bid_amount is NOT exposed as a form question: the LLM confuses
                # salary numbers from the JD with bid amounts and sends wrong
                # currency values. submit() computes the amount from board_token
                # (recommended_bid → budget midpoint → 100 fallback).
                FormQuestion(
                    name="period_days",
                    label="Delivery period (days)",
                    field_type="input_text",
                    required=False,
                ),
            ],
        )

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        # 1. Load credentials
        try:
            from envoy.credentials.store import CredentialsStore
            store = CredentialsStore()
            auth_hash = store.get("freelancer_auth_hash")
            xsrf_token = store.get("freelancer_xsrf_token")
            user_id = store.get("freelancer_user_id")
        except Exception as exc:
            return ApplicationResult(
                success=False,
                notes=f"CredentialsStore error: {exc}",
                adapter="freelancer",
            )

        if not auth_hash or not xsrf_token:
            return ApplicationResult(
                success=False,
                notes="Missing freelancer_auth_hash or freelancer_xsrf_token — add via CredentialsStore",
                adapter="freelancer",
            )

        # 2. Parse project_id from external_id
        external_id = job.get("external_id") or ""
        project_id_str = external_id.removeprefix("freelancer_")
        if not project_id_str.isdigit():
            return ApplicationResult(
                success=False,
                notes=f"Cannot parse project_id from external_id {external_id!r}",
                adapter="freelancer",
            )
        project_id = int(project_id_str)

        # 3. Extract answers
        answers_by_name = {a.name: a.value for a in filled_form.answers}
        proposal_text = answers_by_name.get("proposal_text") or ""
        if not proposal_text:
            return ApplicationResult(
                success=False,
                notes="Empty proposal text — LLM generation may have failed",
                adapter="freelancer",
            )

        # 4. Bid amount: answers → board_token pricing context → last-resort fallback
        bid_amount: float | None = None
        raw_amount = answers_by_name.get("bid_amount") or ""
        try:
            if raw_amount:
                bid_amount = float(raw_amount)
        except (ValueError, TypeError):
            pass

        if bid_amount is None:
            ctx: dict = json.loads(filled_form.form_spec.board_token or "{}") or {}
            recommended = ctx.get("recommended_bid")
            b_min = ctx.get("budget_min")
            b_max = ctx.get("budget_max")
            if recommended:
                bid_amount = float(recommended)
            elif b_min is not None and b_max is not None:
                bid_amount = (float(b_min) + float(b_max)) / 2
            else:
                bid_amount = 100.0

        # 5. Delivery period (days)
        period_str = answers_by_name.get("period_days") or ""
        try:
            period = max(1, int(period_str)) if period_str else 14
        except (ValueError, TypeError):
            period = 14

        # 6. POST bid
        # Build freelancer-auth-v2 header: "{user_id};{url_decoded_auth_hash}"
        # The auth_hash from CredentialsStore is URL-encoded; the header needs decoded form.
        auth_v2 = f"{user_id};{urllib.parse.unquote(auth_hash)}" if user_id else ""

        cookie_parts = [
            f"GETAFREE_AUTH_HASH_V2={auth_hash}",
            f"XSRF-TOKEN={xsrf_token}",
        ]
        if user_id:
            cookie_parts.append(f"GETAFREE_USER_ID={user_id}")
        cookie_header = "; ".join(cookie_parts)

        payload = {
            "project_id": project_id,
            "bidder_id": int(user_id) if user_id else None,
            "amount": bid_amount,
            "period": period,
            "description": proposal_text,
            "milestone_percentage": 100,
        }
        logger.info(
            "Freelancer bid: project_id=%s amount=%.2f period=%d",
            project_id, bid_amount, period,
        )
        try:
            resp = httpx.post(
                _BID_URL + "?webapp=1&compact=true&new_errors=true&new_pools=true",
                json=payload,
                headers={
                    "Cookie": cookie_header,
                    "X-XSRF-TOKEN": xsrf_token,
                    "freelancer-auth-v2": auth_v2,
                    "freelancer-app-locale": "en",
                    "freelancer-app-name": "main",
                    "freelancer-app-platform": "web",
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "User-Agent": _USER_AGENT,
                },
                timeout=_TIMEOUT,
                follow_redirects=False,
            )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise ATSBlockedError(f"Freelancer bid POST network error: {exc}") from exc

        if resp.status_code == 401:
            raise ATSSessionExpiredError(
                "freelancer",
                f"Freelancer session expired (HTTP 401) — refresh freelancer_auth_hash + xsrf_token",
            )
        if resp.status_code == 403:
            # Project-level restriction (premium/verified requirement) — recoverable
            try:
                err_msg = resp.json().get("message", "")
            except Exception:
                err_msg = ""
            return ApplicationResult(
                success=False,
                notes=f"Freelancer bid restricted (403): {err_msg[:200]}",
                adapter="freelancer",
            )
        if resp.status_code == 422:
            # Validation error — parse message for known soft failures
            try:
                body422 = resp.json()
                msg = body422.get("message", "") or ""
                err422 = body422.get("error_code", "") or ""
            except Exception:
                msg, err422 = "", ""
            logger.warning("Freelancer bid 422: %s (project_id=%s)", msg[:200], project_id)
            # Minimum balance requirement — surfaces as "must have at least $X USD".
            # Treat as a soft failure (stays at awaiting_approval for manual retry
            # once account is topped up). Notes field prefixed so runner can identify.
            if "BID_MINIMUM_REQUIREMENT" in err422 or "minimum" in msg.lower():
                logger.warning(
                    "Freelancer bid: account balance too low for project_id=%s — %s",
                    project_id, msg[:200],
                )
                return ApplicationResult(
                    success=False,
                    notes=f"balance_required: {msg[:200]}",
                    adapter="freelancer",
                )
            return ApplicationResult(
                success=False,
                notes=f"Bid validation error: {msg[:200]}",
                adapter="freelancer",
            )
        if resp.status_code == 429:
            raise ATSBlockedError("Freelancer rate-limited (HTTP 429)")
        if resp.status_code >= 500:
            raise ATSBlockedError(f"Freelancer server error HTTP {resp.status_code}")

        try:
            data = resp.json()
        except Exception:
            return ApplicationResult(
                success=False,
                notes=f"Non-JSON response HTTP {resp.status_code}",
                adapter="freelancer",
            )

        if data.get("status") == "success":
            bid_id = str((data.get("result") or {}).get("id") or "")
            logger.info("Freelancer bid submitted: project_id=%s bid_id=%s", project_id, bid_id)
            return ApplicationResult(
                success=True,
                external_id=bid_id or None,
                adapter="freelancer",
            )

        error_code = str(data.get("error_code") or data.get("message") or resp.status_code)
        # Connects exhausted — recoverable, stay at awaiting_approval
        if any(kw in error_code.upper() for kw in ("CONNECT", "CREDIT", "INSUFFICIENT")):
            logger.warning("Freelancer bid: insufficient Connects — %s", error_code)
            return ApplicationResult(
                success=False,
                notes=f"Insufficient Connects: {error_code}",
                adapter="freelancer",
            )

        logger.warning("Freelancer bid API error: %s (project_id=%s)", error_code, project_id)
        return ApplicationResult(
            success=False,
            notes=f"Bid API error: {error_code}",
            adapter="freelancer",
        )
