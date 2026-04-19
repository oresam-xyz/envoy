"""Gmail OAuth 2.0 re-authentication routes (Phase 5f)."""
from __future__ import annotations

import base64
import hashlib
import os
import secrets
import time
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import RedirectResponse

from envoy.credentials.store import CredentialsError, CredentialsStore

router = APIRouter(tags=["oauth"])

_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.events",
]
_REDIRECT_URI = "http://localhost:8000/api/oauth/gmail/callback"
_SETTINGS_URL = "/settings"
_STATE_TTL = 600  # 10 minutes

# state -> (timestamp, code_verifier)
_pending_states: dict[str, tuple[float, str]] = {}


def _pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode()
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()
    ).rstrip(b"=").decode()
    return verifier, challenge


def _get_store() -> CredentialsStore:
    try:
        return CredentialsStore()
    except CredentialsError as exc:
        raise HTTPException(status_code=503, detail=str(exc))


@router.get("/gmail/start")
def gmail_auth_start(store: CredentialsStore = Depends(_get_store)) -> RedirectResponse:
    try:
        from google_auth_oauthlib.flow import Flow
    except ImportError:
        raise HTTPException(status_code=500, detail="google-auth-oauthlib is not installed.")

    client_id = store.get("gmail_client_id")
    client_secret = store.get("gmail_client_secret")
    if not client_id or not client_secret:
        raise HTTPException(
            status_code=400,
            detail="gmail_client_id and gmail_client_secret must be set before re-authenticating.",
        )

    client_config: dict[str, Any] = {
        "web": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
            "redirect_uris": [_REDIRECT_URI],
        }
    }
    flow = Flow.from_client_config(client_config, scopes=_SCOPES, redirect_uri=_REDIRECT_URI)
    state = secrets.token_urlsafe(24)
    code_verifier, code_challenge = _pkce_pair()
    auth_url, _ = flow.authorization_url(
        access_type="offline",
        prompt="consent",
        state=state,
        code_challenge=code_challenge,
        code_challenge_method="S256",
    )
    _pending_states[state] = (time.time(), code_verifier)
    return RedirectResponse(auth_url)


@router.get("/gmail/callback")
def gmail_auth_callback(
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    store: CredentialsStore = Depends(_get_store),
) -> RedirectResponse:
    if error:
        return RedirectResponse(f"{_SETTINGS_URL}?gmail_auth=error&reason={error}")

    if not state or state not in _pending_states:
        return RedirectResponse(f"{_SETTINGS_URL}?gmail_auth=error&reason=invalid_state")

    ts, code_verifier = _pending_states.pop(state)
    if time.time() - ts > _STATE_TTL:
        return RedirectResponse(f"{_SETTINGS_URL}?gmail_auth=error&reason=state_expired")

    if not code:
        return RedirectResponse(f"{_SETTINGS_URL}?gmail_auth=error&reason=no_code")

    try:
        from google_auth_oauthlib.flow import Flow

        client_id = store.get("gmail_client_id") or ""
        client_secret = store.get("gmail_client_secret") or ""
        client_config: dict[str, Any] = {
            "web": {
                "client_id": client_id,
                "client_secret": client_secret,
                "auth_uri": "https://accounts.google.com/o/oauth2/auth",
                "token_uri": "https://oauth2.googleapis.com/token",
                "redirect_uris": [_REDIRECT_URI],
            }
        }
        flow = Flow.from_client_config(client_config, scopes=_SCOPES, redirect_uri=_REDIRECT_URI)
        flow.fetch_token(code=code, code_verifier=code_verifier)
        creds = flow.credentials
        if not creds.refresh_token:
            return RedirectResponse(
                f"{_SETTINGS_URL}?gmail_auth=error&reason=no_refresh_token"
            )
        store.set("gmail_refresh_token", creds.refresh_token)
    except Exception as exc:
        reason = str(exc)[:120].replace(" ", "+")
        return RedirectResponse(f"{_SETTINGS_URL}?gmail_auth=error&reason={reason}")

    return RedirectResponse(f"{_SETTINGS_URL}?gmail_auth=success")
