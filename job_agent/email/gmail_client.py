"""
Gmail API client — Phase 5a.

Wraps the Gmail v1 REST API. Credentials are passed in directly (loaded
from CredentialsStore by the caller).

Required credentials (keys in CredentialsStore):
    gmail_client_id
    gmail_client_secret
    gmail_refresh_token

OAuth scopes needed when generating the refresh token:
    https://www.googleapis.com/auth/gmail.readonly
    https://www.googleapis.com/auth/gmail.modify
"""

from __future__ import annotations

_TOKEN_URI = "https://oauth2.googleapis.com/token"
_SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
]


class GmailClientError(Exception):
    pass


class GmailClient:
    """Thin wrapper around the Gmail v1 REST API.

    All Google library imports are deferred to __init__ so the rest of the
    codebase works without the ``[email]`` extras installed.
    """

    def __init__(self, client_id: str, client_secret: str, refresh_token: str) -> None:
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build
        except ImportError as exc:
            raise GmailClientError(
                "Gmail dependencies not installed. Run: pip install 'job-agent[email]'"
            ) from exc

        creds = Credentials(
            token=None,
            refresh_token=refresh_token,
            token_uri=_TOKEN_URI,
            client_id=client_id,
            client_secret=client_secret,
            scopes=_SCOPES,
        )
        creds.refresh(Request())  # fail fast on bad credentials
        self._service = build("gmail", "v1", credentials=creds, cache_discovery=False)

    def get_profile(self) -> dict:
        """Return the authenticated user's Gmail profile."""
        return self._service.users().getProfile(userId="me").execute()

    def list_unread_message_ids(self, max_results: int = 100) -> list[str]:
        """Return IDs of unread messages in the inbox."""
        result = (
            self._service.users()
            .messages()
            .list(userId="me", q="is:unread in:inbox", maxResults=max_results)
            .execute()
        )
        return [m["id"] for m in result.get("messages", [])]

    def get_message(self, message_id: str) -> dict:
        """Fetch a full message by ID (format='full')."""
        return (
            self._service.users()
            .messages()
            .get(userId="me", id=message_id, format="full")
            .execute()
        )

    def mark_read(self, message_id: str) -> None:
        """Remove the UNREAD label from a message."""
        self._service.users().messages().modify(
            userId="me",
            id=message_id,
            body={"removeLabelIds": ["UNREAD"]},
        ).execute()
