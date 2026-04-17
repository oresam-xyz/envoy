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

import base64
import logging
from email.encoders import encode_base64
from email.mime.application import MIMEApplication
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from pathlib import Path

logger = logging.getLogger("envoy.email.gmail_client")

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
                # No historyTypes filter: thread-reply messages arrive as bare
                # 'messages' records without a 'messagesAdded' event, so filtering
                # to messageAdded silently drops them.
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
                # Collect from bare 'messages' list — covers both explicit
                # messagesAdded events and thread-continuation bare records.
                for msg in record.get("messages", []):
                    msg_id = msg["id"]
                    if msg_id not in message_ids:
                        message_ids.append(msg_id)

            new_history_id = result.get("historyId", new_history_id)
            page_token = result.get("nextPageToken")
            if not page_token:
                break

        return message_ids, new_history_id

    def thread_has_reply(self, thread_id: str) -> bool:
        """Return True if the given thread has more than one message (i.e. has been replied to)."""
        try:
            thread = self._service.users().threads().get(
                userId="me", id=thread_id, format="minimal"
            ).execute()
            return len(thread.get("messages", [])) > 1
        except Exception:
            return False

    def has_reply_from(self, sender_email: str) -> bool:
        """Return True if any message from sender_email exists in the inbox."""
        result = self._service.users().messages().list(
            userId="me", q=f"from:{sender_email}", maxResults=1
        ).execute()
        return bool(result.get("messages"))

    def search_messages(self, query: str, max_results: int = 10) -> list[dict]:
        """Search messages using Gmail search syntax (e.g. 'from:noreply@example.com subject:interview').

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

    def send_message(
        self,
        to: str,
        subject: str,
        body: str,
        from_address: str | None = None,
        resume_path: str | None = None,
        attachment_filename: str | None = None,
    ) -> tuple[str, str]:
        """Send an email via the Gmail API. Returns (message_id, thread_id).

        Args:
            to:           Recipient address.
            subject:      Email subject line.
            body:         Plain-text body.
            from_address: Optional From header override (e.g. user+app42@gmail.com).
                          Gmail accepts +alias variants of the authenticated account.
            resume_path:  Absolute path to a PDF to attach. Skipped if None or
                          the file does not exist.

        Returns:
            The Gmail message ID of the sent message.

        Raises:
            GmailClientError: If the API call fails.
        """
        attach_file = resume_path and Path(resume_path).is_file()

        if attach_file:
            msg: MIMEMultipart | MIMEText = MIMEMultipart("mixed")
            msg.attach(MIMEText(body, "plain", "utf-8"))
            attach_path = Path(resume_path)
            file_bytes = attach_path.read_bytes()
            # Determine subtype from extension; fall back to octet-stream
            ext = attach_path.suffix.lower().lstrip(".")
            _EXT_SUBTYPE = {"pdf": "pdf", "docx": "vnd.openxmlformats-officedocument.wordprocessingml.document", "doc": "msword", "rtf": "rtf"}
            subtype = _EXT_SUBTYPE.get(ext, "octet-stream")
            part = MIMEApplication(file_bytes, _subtype=subtype)
            part.add_header(
                "Content-Disposition",
                "attachment",
                filename=attachment_filename or attach_path.name,
            )
            msg.attach(part)
        else:
            msg = MIMEText(body, "plain", "utf-8")

        msg["To"] = to
        msg["Subject"] = subject
        if from_address:
            msg["From"] = from_address

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        try:
            result = self._service.users().messages().send(
                userId="me", body={"raw": raw}
            ).execute()
        except Exception as exc:
            raise GmailClientError(f"send_message failed: {exc}") from exc

        logger.info(
            "Email sent to %s (message_id=%s)", to, result.get("id"),
            extra={"phase": "email", "action": "send"},
        )
        return result["id"], result.get("threadId", "")

    def send_reply(
        self,
        to: str,
        subject: str,
        body: str,
        thread_id: str,
        in_reply_to_message_id: str,
        resume_path: str | None = None,
        attachment_filename: str | None = None,
    ) -> str:
        """Send a reply that threads into an existing Gmail conversation.

        Sets In-Reply-To and References headers so Gmail places the message in
        the correct thread rather than starting a new one.

        Args:
            to:                      Recipient address.
            subject:                 Subject line (should start with "Re: ").
            body:                    Plain-text reply body.
            thread_id:               Gmail threadId of the conversation.
            in_reply_to_message_id:  Gmail message ID (``id`` field) of the
                                     message being replied to.
            resume_path:             Absolute path to a PDF to attach. Skipped if None.

        Returns:
            The Gmail message ID of the sent reply.

        Raises:
            GmailClientError: If the API call fails.
        """
        attach_file = resume_path and Path(resume_path).is_file()

        if attach_file:
            msg: MIMEMultipart | MIMEText = MIMEMultipart("mixed")
            msg.attach(MIMEText(body, "plain", "utf-8"))
            attach_path = Path(resume_path)
            file_bytes = attach_path.read_bytes()
            ext = attach_path.suffix.lower().lstrip(".")
            _EXT_SUBTYPE = {"pdf": "pdf", "docx": "vnd.openxmlformats-officedocument.wordprocessingml.document", "doc": "msword", "rtf": "rtf"}
            subtype = _EXT_SUBTYPE.get(ext, "octet-stream")
            part = MIMEApplication(file_bytes, _subtype=subtype)
            part.add_header(
                "Content-Disposition",
                "attachment",
                filename=attachment_filename or attach_path.name,
            )
            msg.attach(part)
        else:
            msg = MIMEText(body, "plain", "utf-8")

        msg["To"] = to
        msg["Subject"] = subject
        msg["In-Reply-To"] = in_reply_to_message_id
        msg["References"] = in_reply_to_message_id

        raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()
        try:
            result = self._service.users().messages().send(
                userId="me",
                body={"raw": raw, "threadId": thread_id},
            ).execute()
        except Exception as exc:
            raise GmailClientError(f"send_reply failed: {exc}") from exc

        logger.info(
            "Reply sent to %s (thread_id=%s, message_id=%s)",
            to, thread_id, result.get("id"),
            extra={"phase": "email", "action": "send_reply"},
        )
        return result["id"]

    def fetch_attachment_bytes(self, message_id: str, attachment_id: str) -> bytes | None:
        """Fetch an attachment stored server-side by attachmentId.

        Gmail stores attachments > ~10 KB as separate resources rather than
        inline base64 in the message payload. This fetches the raw bytes.

        Returns:
            Raw bytes of the attachment, or None if the fetch fails.
        """
        try:
            result = self._service.users().messages().attachments().get(
                userId="me",
                messageId=message_id,
                id=attachment_id,
            ).execute()
            data = result.get("data", "")
            return base64.urlsafe_b64decode(data + "==") if data else None
        except Exception as exc:
            logger.warning(
                "Failed to fetch attachment (message_id=%s, attachment_id=%s): %s",
                message_id, attachment_id, exc,
                extra={"phase": "email", "action": "fetch_attachment"},
            )
            return None
