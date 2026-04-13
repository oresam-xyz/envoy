"""
PeoplePerHour ATS adapter.

Session strategy (tried in order):
  1. BrowserManager (Chrome CDP) — used when the Envoy Chrome profile is logged
     in to PPH.  Provides CSRF token via window.PPH.csrfToken.
  2. Firefox cookie file (~/.mozilla/firefox/*/cookies.sqlite) — automatic
     fallback when Chrome has a guest session.  No CSRF token needed; the
     endpoint accepts requests authenticated by the ``api`` cookie alone.

The endpoint (POST /stream/createProposalFromJob) returns {"success":true} for
ALL requests including unauthenticated ones — this is a PPH quirk used to
prevent session-state enumeration.  Success is determined by error=false AND
the presence of a bid_id in the response body, NOT by success=true.

Form fields:
  proposal_text  — textarea labelled "Proposal"
                   ApplicationRunner injects the LLM-generated freelance pitch
                   (generate_freelance_proposal) into this field before submit.
  bid_amount     — NOT exposed as a form question (LLM never sees it).
                   submit() computes it from board_token budget context:
                     salary_max → salary_min → None (blocks auto-submit).
                   Hourly listings use salary_max as the hourly rate.

PPH POST quirks discovered during integration:
  - CSRF token is NOT enforced on this endpoint (empty string accepted).
  - Proposal[deposit] = 30% of bid is required; omitting it returns
    {"error":true, "errorText": ["minimum price is £X"]}.
  - Fixed-price projects require ProposalDetail[0][description/cost] line items;
    omitting them returns {"errors":{"proposal":{"1":["cannot be blank"]}}}.
  - Proposal[bid_desc] must be a single-line string (no newlines, ≤40 chars).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from typing import TYPE_CHECKING

import httpx

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormQuestion, FormSpec
from envoy.browser.firefox_cookies import read_firefox_cookies, verify_session_httpx

if TYPE_CHECKING:
    from envoy.browser.manager import BrowserManager

logger = logging.getLogger("envoy.ats.peopleperhour")

_BASE_URL = "https://www.peopleperhour.com"
_SUBMIT_URL = f"{_BASE_URL}/stream/createProposalFromJob"
_TIMEOUT = 30.0
_NAV_TIMEOUT = 20_000  # ms — Playwright navigation timeout

_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_FF_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64; rv:136.0) Gecko/20100101 Firefox/136.0"
)

# Matches the numeric job ID at the end of a PPH job URL:
# /freelance-jobs/technology-programming/.../some-title-4487180
_JOB_ID_RE = re.compile(r"-(\d{5,})$")

_LOGIN_URL_SIGNALS = ("/site/login", "/login", "/sign-in", "/signin")
_LOGIN_TITLE_SIGNALS = ("log in", "sign in", "login", "sign up")

def _extract_proj_id(url: str) -> str | None:
    """Extract the numeric project ID from the end of a PPH job URL."""
    m = _JOB_ID_RE.search(url.rstrip("/").split("?")[0])
    return m.group(1) if m else None


class PeoplePerHourATSAdapter(ATSAdapter):
    """ATS adapter for PeoplePerHour freelance project applications.

    Submits proposals via PPH's Yii2 POST endpoint.  Session cookies come from
    the Envoy Chrome profile (BrowserManager) when available, or automatically
    fall back to the Firefox cookie store when Chrome has a guest session.
    """

    can_auto_submit = True
    source_name = "peopleperhour"

    def __init__(
        self,
        browser: "BrowserManager | None" = None,
        db=None,
    ) -> None:
        self._browser = browser
        self._db = db

    def detect(self, apply_url: str) -> bool:
        return "peopleperhour.com/freelance-jobs/" in (apply_url or "")

    def get_form(self, job: dict) -> FormSpec:
        apply_url = job.get("apply_url") or ""
        proj_id = _extract_proj_id(apply_url)

        # Store proj_id, url, and budget context so submit() can compute the bid
        # amount without LLM involvement (avoids currency/period confusion).
        board_token = json.dumps({
            "proj_id": proj_id,
            "url": apply_url,
            "budget": job.get("salary_max") or job.get("salary_min"),
            "salary_period": job.get("salary_period") or "fixed",
        }) if proj_id else None

        return FormSpec(
            job_id=int(job.get("id", 0)),
            ats_type="peopleperhour",
            board_token=board_token,
            content_type="proposal",
            questions=[
                FormQuestion(
                    name="proposal_text",
                    label="Proposal",
                    field_type="textarea",
                    required=True,
                ),
                # bid_amount is NOT a form question — submit() reads it from board_token
                # (salary_max → salary_min) so the LLM never confuses project budget
                # figures with bid amounts.
            ],
        )

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Submit a PPH proposal.

        Tries Chrome BrowserManager first, then falls back to Firefox cookies
        automatically.  Raises ATSSessionExpiredError only when neither source
        yields a valid session.
        """
        return asyncio.get_event_loop().run_until_complete(
            self._submit_async(job, filled_form)
        )

    # ── Async implementation ──────────────────────────────────────────────────

    async def _submit_async(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        # Parse board_token for proj_id and the canonical job URL.
        try:
            token = json.loads(filled_form.form_spec.board_token or "{}")
        except (json.JSONDecodeError, AttributeError):
            token = {}

        proj_id = token.get("proj_id") or _extract_proj_id(job.get("apply_url") or "")
        job_url = token.get("url") or job.get("apply_url") or ""

        if not proj_id:
            return ApplicationResult(
                success=False,
                notes=f"Cannot extract PPH project ID from apply_url: {job.get('apply_url')!r}",
            )

        # Pull proposal text from resolved answers.
        answers = {a.name: a.value for a in filled_form.answers}
        proposal_text = str(answers.get("proposal_text") or "").strip()

        if not proposal_text:
            return ApplicationResult(
                success=False,
                notes="proposal_text is empty — cannot submit PPH application",
            )

        # Bid amount: read from board_token budget context (never from LLM answers).
        budget_raw = token.get("budget")
        if not budget_raw:
            return ApplicationResult(
                success=False,
                notes="bid_amount missing from board_token — no project budget stored at form-fetch time",
            )
        try:
            bid_amount = float(budget_raw)
        except (ValueError, TypeError):
            return ApplicationResult(
                success=False,
                notes=f"board_token budget {budget_raw!r} is not a valid number",
            )

        # Map salary_period → PPH's amt_per_time vocabulary ("fixed" | "hour").
        salary_period = token.get("salary_period") or job.get("salary_period") or "fixed"
        amt_per_time = "hour" if salary_period == "hourly" else "fixed"

        # Single-line bid description for the proposal listing card (≤40 chars).
        bid_desc = re.sub(r"\s+", " ", proposal_text).strip()
        bid_desc = (bid_desc[:37] + "...") if len(bid_desc) > 40 else bid_desc

        # 30% deposit — PPH escrow requirement.  Without it the endpoint returns
        # {"error":true,"errorText":["minimum price is £X"]}.
        deposit = round(bid_amount * 0.30, 2)

        # ── Resolve session cookies ───────────────────────────────────────────
        cookie_dict, csrf_token, user_agent = await self._resolve_session(job_url)

        # ── POST the proposal ─────────────────────────────────────────────────
        payload = {
            "YII_CSRF_TOKEN":                 csrf_token,
            "Proposal[proj_id]":              proj_id,
            "Proposal[amt]":                  str(bid_amount),
            "Proposal[deposit]":              str(deposit),
            "Proposal[amt_per_time]":         amt_per_time,
            "Proposal[bid_desc]":             bid_desc,
            "Proposal[isJob]":                "true",
            "Proposal[featured]":             "0",
            "Proposal[nda_accepted]":         "0",
            "Proposal[emailNotifications]":   "1",
            "Proposal[attempts]":             "1",
            # Fixed-price projects require at least one line item.
            "ProposalDetail[0][description]": "Full project delivery",
            "ProposalDetail[0][cost]":        str(bid_amount),
            "StreamMessage[txt]":             proposal_text,
            "StreamMessage[publish]":         "0",
            "StreamMessage[ackPolicy]":       "0",
        }

        logger.info(
            "PPH: submitting proposal proj_id=%s bid=%.2f %s",
            proj_id, bid_amount, amt_per_time,
            extra={"phase": "ats", "action": "submit_start", "proj_id": proj_id},
        )

        try:
            with httpx.Client(
                cookies=cookie_dict,
                follow_redirects=False,
                timeout=_TIMEOUT,
            ) as client:
                resp = client.post(
                    _SUBMIT_URL,
                    data=payload,
                    headers={
                        "User-Agent":        user_agent,
                        "Referer":           job_url,
                        "X-Requested-With":  "XMLHttpRequest",
                        "Origin":            _BASE_URL,
                    },
                )
        except httpx.RequestError as exc:
            raise ATSBlockedError(f"PPH: network error during submit: {exc}") from exc

        logger.debug(
            "PPH submit response: HTTP %d body=%r",
            resp.status_code, resp.text[:300],
            extra={"phase": "ats", "action": "submit_response"},
        )

        if resp.status_code == 302:
            location = resp.headers.get("location", "")
            logger.info(
                "PPH: submitted proj_id=%s → redirect to %s", proj_id, location,
                extra={"phase": "ats", "action": "submit_success"},
            )
            return ApplicationResult(success=True, external_id=proj_id, adapter="peopleperhour")

        if resp.status_code in (403, 429):
            raise ATSBlockedError(f"PPH: POST blocked HTTP {resp.status_code}")

        # JSON response — PPH returns {"error":false,...,"p":{"bid_id":"..."}} on success.
        # NOTE: PPH returns {"success":true} for ALL unauthenticated requests (false positive).
        #       Rely on error=false + bid_id presence, NOT on success=true alone.
        try:
            body = resp.json()

            if body.get("error"):
                err_text = body.get("errorText") or body.get("errors") or body
                return ApplicationResult(
                    success=False,
                    notes=f"PPH: proposal rejected — {str(err_text)[:300]}",
                )

            bid_id = (
                str(body.get("bid_id") or "")
                or str((body.get("p") or {}).get("bid_id") or "")
            )
            if bid_id:
                logger.info(
                    "PPH: submitted proj_id=%s bid_id=%s stream_id=%s",
                    proj_id, bid_id, body.get("streamId"),
                    extra={"phase": "ats", "action": "submit_success"},
                )
                return ApplicationResult(success=True, external_id=bid_id, adapter="peopleperhour")

            return ApplicationResult(
                success=False,
                notes=f"PPH: ambiguous response — no bid_id: {str(body)[:300]}",
            )

        except Exception:
            pass

        body_lower = resp.text[:500].lower()
        if "login" in body_lower or "sign in" in body_lower:
            raise ATSSessionExpiredError(
                "peopleperhour",
                "PPH: submit returned a login page — session expired",
            )

        return ApplicationResult(
            success=False,
            notes=f"PPH submit: non-JSON HTTP {resp.status_code}: {resp.text[:200]}",
        )

    # ── Session resolution ────────────────────────────────────────────────────

    async def _resolve_session(
        self, job_url: str
    ) -> tuple[dict[str, str], str, str]:
        """Return (cookie_dict, csrf_token, user_agent) for the submission POST.

        Tries Chrome BrowserManager first.  If Chrome has a guest session,
        automatically falls back to the Firefox cookie store.

        Raises ATSSessionExpiredError when neither source has a live session.
        """
        # ── Source 1: Chrome BrowserManager ──────────────────────────────────
        if self._browser is not None:
            try:
                chrome_cookies, csrf_token = await self._get_chrome_session(job_url)
                if chrome_cookies:
                    logger.info(
                        "PPH: using Chrome session",
                        extra={"phase": "ats", "action": "session_chrome"},
                    )
                    return chrome_cookies, csrf_token, _USER_AGENT
            except ATSSessionExpiredError:
                pass  # Chrome is a guest — fall through to Firefox
            except Exception as exc:
                logger.warning(
                    "PPH: Chrome session check failed (%s) — trying Firefox", exc,
                    extra={"phase": "ats", "action": "chrome_session_error"},
                )

        # ── Source 2: Firefox cookie file ─────────────────────────────────────
        ff_cookies = read_firefox_cookies("peopleperhour.com")
        if ff_cookies.get("api"):
            if verify_session_httpx(ff_cookies, job_url, signal="logout", user_agent=_FF_USER_AGENT):
                logger.info(
                    "PPH: using Firefox session (api cookie from ~/.mozilla)",
                    extra={"phase": "ats", "action": "session_firefox"},
                )
                return ff_cookies, "", _FF_USER_AGENT
            else:
                logger.warning(
                    "PPH: Firefox api cookie found but session is expired",
                    extra={"phase": "ats", "action": "firefox_session_expired"},
                )

        raise ATSSessionExpiredError(
            "peopleperhour",
            "PPH: no valid session found — log in to peopleperhour.com in Chrome "
            "or Firefox to enable auto-submit",
        )

    async def _get_chrome_session(
        self, job_url: str
    ) -> tuple[dict[str, str], str]:
        """Navigate to the job page in Chrome and extract cookies + CSRF token.

        Returns (cookie_dict, csrf_token).
        Raises ATSSessionExpiredError when Chrome has a guest (unauthenticated) session.
        """
        assert self._browser is not None

        page = await self._browser.get_page()
        try:
            await page.goto(job_url, timeout=_NAV_TIMEOUT, wait_until="domcontentloaded")
        except Exception as exc:
            raise ATSBlockedError(f"PPH: navigation failed to {job_url!r}: {exc}") from exc

        current_url = page.url.lower()
        if any(s in current_url for s in _LOGIN_URL_SIGNALS):
            raise ATSSessionExpiredError(
                "peopleperhour",
                f"PPH Chrome: redirected to login page ({page.url})",
            )

        # PPH.userData.get is a function for logged-in users, null for guests.
        is_authenticated: bool = await page.evaluate(
            "() => !!(window.PPH && window.PPH.userData && typeof window.PPH.userData.get === 'function')"
        )
        if not is_authenticated:
            raise ATSSessionExpiredError(
                "peopleperhour",
                "PPH Chrome: guest session (PPH.userData.get is null)",
            )

        csrf_token: str = await page.evaluate(
            "() => (window.PPH && window.PPH.csrfToken) ? window.PPH.csrfToken : ''"
        )

        browser_cookies = await page.context.cookies()
        cookie_dict = {
            c["name"]: c["value"]
            for c in browser_cookies
            if "peopleperhour.com" in c.get("domain", "")
        }
        return cookie_dict, csrf_token
