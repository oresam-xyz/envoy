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
                "Gmail dependencies not installed. Run: pip install 'envoy[email]'"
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

    def get_current_history_id(self) -> str:
        """Return the inbox's current historyId (used to seed the cursor on first run)."""
        return self.get_profile()["historyId"]

    def list_message_ids_since(self, start_history_id: str) -> tuple[list[str], str]:
        """Return (message_ids_added, new_history_id) since start_history_id.

        Uses the Gmail History API — independent of read/unread state.
        Returns an empty list (and the same history_id) if nothing new has arrived.
        Raises GmailClientError if the history has expired (historyId too old).
        """
        message_ids: list[str] = []
        new_history_id = start_history_id
        page_token = None

        while True:
            kwargs: dict = {
                "userId": "me",
                "startHistoryId": start_history_id,
                "historyTypes": ["messageAdded"],
                "labelId": "INBOX",
            }
            if page_token:
                kwargs["pageToken"] = page_token

            try:
                result = self._service.users().history().list(**kwargs).execute()
            except Exception as exc:
                # 404 means historyId has expired — caller should reseed
                raise GmailClientError(f"History API error: {exc}") from exc

            for record in result.get("history", []):
                for added in record.get("messagesAdded", []):
                    msg_id = added["message"]["id"]
                    if msg_id not in message_ids:
                        message_ids.append(msg_id)

            new_history_id = result.get("historyId", new_history_id)
            page_token = result.get("nextPageToken")
            if not page_token:
                break

        return message_ids, new_history_id

    def search_messages(self, query: str, max_results: int = 10) -> list[dict]:
        """Search messages using Gmail search syntax (e.g. 'from:indeed.com subject:code').

        Returns a list of full message dicts, most recent first.
        """
        result = self._service.users().messages().list(
            userId="me", q=query, maxResults=max_results
        ).execute()
        messages = result.get("messages", [])
        return [self.get_message(m["id"]) for m in messages]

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
