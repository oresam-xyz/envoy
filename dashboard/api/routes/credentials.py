"""
GET    /api/credentials          — list known credentials with is_set status (values never returned)
PUT    /api/credentials/{key}    — set a credential value
DELETE /api/credentials/{key}    — delete a credential
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, Body, HTTPException

from envoy.credentials.store import CredentialsError, CredentialsStore

router = APIRouter()

_KNOWN_CREDENTIALS: list[dict[str, str]] = [
    {"key": "gmail_client_id",               "label": "Client ID",        "category": "Gmail"},
    {"key": "gmail_client_secret",           "label": "Client Secret",    "category": "Gmail"},
    {"key": "gmail_refresh_token",           "label": "Refresh Token",    "category": "Gmail"},
    {"key": "discord_webhook_url",           "label": "Webhook URL",      "category": "Notifications"},
    {"key": "twocaptcha_api_key",            "label": "API Key",          "category": "CAPTCHA (2captcha)"},
    {"key": "careerjunction_email",          "label": "Email",            "category": "Job Boards"},
    {"key": "careerjunction_password",       "label": "Password",         "category": "Job Boards"},
    {"key": "executive_placements_username", "label": "Username",         "category": "Job Boards"},
    {"key": "executive_placements_password", "label": "Password",         "category": "Job Boards"},
    {"key": "offerzen_email",                "label": "Email",            "category": "Job Boards"},
    {"key": "offerzen_password",             "label": "Password",         "category": "Job Boards"},
    {"key": "freelancer_auth_hash",          "label": "Auth Hash (GETAFREE_AUTH_HASH_V2)", "category": "Freelancer.com"},
    {"key": "freelancer_xsrf_token",         "label": "XSRF Token",           "category": "Freelancer.com"},
    {"key": "freelancer_user_id",            "label": "User ID",              "category": "Freelancer.com"},
    {"key": "twine_auth_cookie",             "label": "Auth Cookie",          "category": "Twine"},
    {"key": "twine_sid_cookie",              "label": "Session Cookie (sid)",  "category": "Twine"},
    {"key": "truelancer_jwt_token",          "label": "JWT Token (token cookie)", "category": "Truelancer"},
    {"key": "github_token",                  "label": "Personal Access Token", "category": "GitHub"},
    {"key": "gitlab_token",                  "label": "Personal Access Token", "category": "GitLab"},
]

_KNOWN_KEYS: set[str] = {c["key"] for c in _KNOWN_CREDENTIALS}
_CUSTOM_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{1,63}$")


def _store() -> CredentialsStore:
    return CredentialsStore()


def _check_available() -> CredentialsStore:
    """Return a store instance, or raise HTTP 503 if master password is missing."""
    try:
        store = _store()
        # Force a load to validate the master password is accessible
        store._load()
        return store
    except CredentialsError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


# ------------------------------------------------------------------
# GET /api/credentials
# ------------------------------------------------------------------

@router.get("")
async def list_credentials() -> dict[str, Any]:
    try:
        store = _store()
        data = store._load()
        available = True
    except CredentialsError:
        return {"available": False, "keys": []}

    keys_with_status = [
        {
            "key": cred["key"],
            "label": cred["label"],
            "category": cred["category"],
            "is_set": cred["key"] in data and bool(data[cred["key"]]),
        }
        for cred in _KNOWN_CREDENTIALS
    ]
    return {"available": available, "keys": keys_with_status}


# ------------------------------------------------------------------
# GET /api/credentials/{key}/reveal
# ------------------------------------------------------------------

@router.get("/{key}/reveal")
async def reveal_credential(key: str) -> dict[str, Any]:
    store = _check_available()
    value = store.get(key)
    if value is None:
        raise HTTPException(status_code=404, detail=f"Credential '{key}' is not set.")
    return {"key": key, "value": value}


# ------------------------------------------------------------------
# PUT /api/credentials/{key}
# ------------------------------------------------------------------

@router.put("/{key}")
async def set_credential(
    key: str,
    body: dict[str, Any] = Body(...),
) -> dict[str, Any]:
    # Validate key name
    if key not in _KNOWN_KEYS and not _CUSTOM_KEY_RE.match(key):
        raise HTTPException(
            status_code=422,
            detail=f"Invalid credential key '{key}'. Use lowercase letters, digits, and underscores.",
        )

    value = body.get("value", "")
    if not isinstance(value, str) or not value:
        raise HTTPException(status_code=422, detail="'value' must be a non-empty string.")

    store = _check_available()
    store.set(key, value)
    return {"key": key, "is_set": True}


# ------------------------------------------------------------------
# DELETE /api/credentials/{key}
# ------------------------------------------------------------------

@router.delete("/{key}")
async def delete_credential(key: str) -> dict[str, Any]:
    store = _check_available()
    store.delete(key)
    return {"key": key, "is_set": False}
