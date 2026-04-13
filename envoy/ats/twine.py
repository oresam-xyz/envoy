"""
Twine (twine.net) ATS adapter.

Handles proposal generation and submission for native Twine jobs
(apply_url contains "twine.net/ats/"). External Twine jobs are routed to
other ATS adapters by the ATS classifier.

Submit API: POST https://www.twine.net/api/messages?include=message.notice
  Content-Type: application/x-www-form-urlencoded
  Auth: cookie-only (auth + twine_sid — no CSRF token required)
  Response: HTTP 201 + {"message": {"id": <msg_id>, ...}}

Credentials required (stored in CredentialsStore):
  twine_auth_cookie — value of the "auth" cookie
  twine_sid_cookie  — value of the "twine_sid" cookie
"""

from __future__ import annotations

import json
import logging
import re

import httpx

from envoy.ats.base import ATSAdapter, ATSBlockedError, ATSSessionExpiredError
from envoy.ats.schemas import ApplicationResult, FilledForm, FormQuestion, FormSpec
from envoy.credentials.store import CredentialsStore

logger = logging.getLogger("envoy.ats.twine")

_COLLAB_ID_RE = re.compile(r"/ats/([a-zA-Z0-9]+)")
_SINGLE_COLLAB_URL = "https://www.twine.net/api/notices/collaboration/{}"
_SUBMIT_URL = "https://www.twine.net/api/messages?include=message.notice"
_TIMEOUT = 20.0
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _extract_collab_id(apply_url: str) -> str | None:
    """Extract the alphanumeric collab_id from a Twine ATS URL.

    Handles both short-form (/ats/WnAYzW) and slug-suffixed
    (/ats/b9fdv0-cl-full-stack-developer) URLs.
    """
    m = _COLLAB_ID_RE.search(apply_url or "")
    return m.group(1) if m else None


def _fetch_collab(collab_id: str) -> dict:
    """GET /api/notices/collaboration/{collab_id}.

    Returns a dict with keys ``notice_id`` (int | None) and
    ``num_of_pitches`` (int).  Never raises — returns safe defaults on any
    network or parse failure.
    """
    try:
        resp = httpx.get(
            _SINGLE_COLLAB_URL.format(collab_id),
            headers={"Accept": "application/json", "User-Agent": _USER_AGENT},
            timeout=10.0,
            follow_redirects=True,
        )
        if resp.status_code == 200:
            data = resp.json()
            collab = data.get("collaboration") or data
            return {
                "notice_id": collab.get("id"),
                "num_of_pitches": int(collab.get("num_of_pitches") or 0),
            }
    except Exception as exc:
        logger.debug("Twine: collab fetch failed for %r: %s", collab_id, exc)
    return {"notice_id": None, "num_of_pitches": 0}


class TwineATSAdapter(ATSAdapter):
    """ATS adapter for Twine.net native apply (twine.net/ats/ URLs)."""

    can_auto_submit = True
    source_name = "twine"

    def detect(self, apply_url: str) -> bool:
        return "twine.net/ats/" in (apply_url or "")

    def get_form(self, job) -> FormSpec:  # type: ignore[override]
        raw = job.get("raw", {}) if isinstance(job, dict) else getattr(job, "raw", {}) or {}
        stored_pitches: int = int(raw.get("num_of_pitches") or 0)
        no_limits: bool = bool(raw.get("no_pitch_limits", False))
        apply_url: str = (
            job.get("apply_url", "") if isinstance(job, dict) else getattr(job, "apply_url", "")
        ) or ""

        collab_id = _extract_collab_id(apply_url) or ""
        notice_id: int | None = None

        if not no_limits:
            collab_info = _fetch_collab(collab_id) if collab_id else {"notice_id": None, "num_of_pitches": stored_pitches}
            current_pitches = collab_info["num_of_pitches"]
            notice_id = collab_info["notice_id"]

            if current_pitches != stored_pitches:
                logger.info(
                    "Twine: pitch count updated %d → %d for %r",
                    stored_pitches,
                    current_pitches,
                    apply_url,
                )
            if current_pitches >= 25:
                raise ATSBlockedError(
                    f"Twine listing has reached the pitch limit "
                    f"({current_pitches}/25) — cannot bid on free account"
                )
        else:
            # Pro account — no cap; still fetch notice_id for submit
            if collab_id:
                collab_info = _fetch_collab(collab_id)
                notice_id = collab_info["notice_id"]

        board_token = json.dumps({
            "collab_id": collab_id,
            "notice_id": notice_id,
            "budget_min": job.get("salary_min") if isinstance(job, dict) else getattr(job, "salary_min", None),
            "budget_max": job.get("salary_max") if isinstance(job, dict) else getattr(job, "salary_max", None),
            "currency": (job.get("salary_currency") if isinstance(job, dict) else getattr(job, "salary_currency", None)) or "USD",
        })

        return FormSpec(
            job_id=int(job.get("id", 0)) if isinstance(job, dict) else getattr(job, "id", 0),
            ats_type="twine",
            board_token=board_token,
            content_type="proposal",
            questions=[
                FormQuestion(
                    name="proposal_text",
                    label="Proposal (cover letter)",
                    field_type="textarea",
                    required=True,
                ),
            ],
        )

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        # --- Parse board_token ---
        try:
            token: dict = json.loads(filled_form.form_spec.board_token or "{}")
        except (json.JSONDecodeError, AttributeError):
            token = {}

        collab_id: str = token.get("collab_id") or _extract_collab_id(job.get("apply_url") or "") or ""
        notice_id = token.get("notice_id")

        if not collab_id:
            return ApplicationResult(
                success=False,
                notes="Twine: cannot extract collab_id from apply_url",
                adapter="twine",
            )

        # --- Resolve notice_id if missing from board_token ---
        if notice_id is None:
            collab_info = _fetch_collab(collab_id)
            notice_id = collab_info["notice_id"]

        if notice_id is None:
            return ApplicationResult(
                success=False,
                notes=f"Twine: cannot resolve numeric notice_id for collab_id={collab_id!r}",
                adapter="twine",
            )

        # --- Re-check pitch cap (fresh count — time may have passed since get_form) ---
        no_limits: bool = bool((job.get("raw") or {}).get("no_pitch_limits", False))
        if not no_limits:
            collab_info = _fetch_collab(collab_id)
            current_pitches = collab_info["num_of_pitches"]
            if current_pitches >= 25:
                raise ATSBlockedError(
                    f"Twine listing has reached the pitch limit "
                    f"({current_pitches}/25) at submit time — aborting"
                )

        # --- Credentials ---
        store = CredentialsStore()
        auth_cookie = store.get("twine_auth_cookie")
        sid_cookie = store.get("twine_sid_cookie")

        if not auth_cookie or not sid_cookie:
            raise ATSSessionExpiredError(
                "twine",
                "Twine credentials not stored — set twine_auth_cookie and twine_sid_cookie "
                "via CredentialsStore().set(...)",
            )

        # --- Extract proposal text ---
        answers = {a.name: a.value for a in filled_form.answers}
        proposal_text = str(answers.get("proposal_text") or "").strip()

        if not proposal_text:
            return ApplicationResult(
                success=False,
                notes="Twine: proposal_text is empty — cannot submit",
                adapter="twine",
            )

        # --- Compute bid amount in cents ---
        # budget_max → budget_min → midpoint → 0 (negotiable)
        amount_cents = 0
        b_max = token.get("budget_max")
        b_min = token.get("budget_min")
        try:
            if b_max is not None:
                amount_cents = int(float(b_max) * 100)
            elif b_min is not None:
                amount_cents = int(float(b_min) * 100)
        except (ValueError, TypeError):
            amount_cents = 0

        # --- POST ---
        data = {
            "notice_id": str(notice_id),
            "message": proposal_text,
            "amount": str(amount_cents),
            "related_projects[]": "",
            "available_at": "",
            "share_resume": "0",
        }
        headers = {
            "Cookie": f"auth={auth_cookie}; twine_sid={sid_cookie}",
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
            "X-Requested-With": "XMLHttpRequest",
            "User-Agent": _USER_AGENT,
            "Referer": job.get("apply_url") or "https://www.twine.net/",
        }

        try:
            resp = httpx.post(
                _SUBMIT_URL,
                data=data,
                headers=headers,
                timeout=_TIMEOUT,
                follow_redirects=False,
            )
        except httpx.RequestError as exc:
            raise ATSBlockedError(f"Twine: network error during submit: {exc}") from exc

        status = resp.status_code

        if status == 401:
            raise ATSSessionExpiredError("twine", "Twine session expired — re-authenticate")

        if status in (403, 429):
            raise ATSBlockedError(f"Twine: submit blocked HTTP {status}")

        if status == 422:
            try:
                body = resp.text[:300]
            except Exception:
                body = str(status)
            return ApplicationResult(
                success=False,
                notes=f"Twine: validation error — {body}",
                adapter="twine",
            )

        if status == 201:
            try:
                msg_id = str(resp.json()["message"]["id"])
            except (KeyError, ValueError, TypeError):
                msg_id = None
            return ApplicationResult(
                success=True,
                external_id=msg_id,
                adapter="twine",
            )

        return ApplicationResult(
            success=False,
            notes=f"Twine: unexpected HTTP {status}",
            adapter="twine",
        )
