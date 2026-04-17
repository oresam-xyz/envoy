"""
Google Calendar API client.

Reuses the same OAuth credentials as GmailClient:
    gmail_client_id
    gmail_client_secret
    gmail_refresh_token

The refresh token must have been obtained with the calendar.events scope —
run tools/get_gmail_refresh_token.py to re-auth with expanded scopes.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

logger = logging.getLogger("envoy.calendar.client")

_TOKEN_URI = "https://oauth2.googleapis.com/token"
_SCOPES = [
    "https://www.googleapis.com/auth/calendar.events",
]


class CalendarClientError(Exception):
    pass


def _parse_dt(dt_dict: dict) -> datetime | None:
    """Parse a Google Calendar start/end dict to a timezone-aware datetime."""
    if "dateTime" in dt_dict:
        try:
            return datetime.fromisoformat(dt_dict["dateTime"])
        except Exception:
            return None
    if "date" in dt_dict:
        try:
            from datetime import date
            d = date.fromisoformat(dt_dict["date"])
            return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)
        except Exception:
            return None
    return None


class GoogleCalendarClient:
    """Thin wrapper around the Google Calendar v3 API.

    All Google library imports are deferred to __init__ so the rest of the
    codebase works without the google-api-python-client extras installed.
    """

    def __init__(self, client_id: str, client_secret: str, refresh_token: str) -> None:
        try:
            from google.auth.transport.requests import Request
            from google.oauth2.credentials import Credentials
            from googleapiclient.discovery import build
        except ImportError as exc:
            raise CalendarClientError(
                "Calendar dependencies not installed. Run: pip install 'envoy[email]'"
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
        self._service = build("calendar", "v3", credentials=creds, cache_discovery=False)

    def list_events(
        self,
        start: datetime,
        end: datetime,
        calendar_id: str = "primary",
    ) -> list[dict]:
        """Return events between start and end.

        Recurring events are expanded into individual instances.
        Returns dicts with keys: summary, start_dt, end_dt, is_recurring, event_id, ical_uid.
        """
        result = self._service.events().list(
            calendarId=calendar_id,
            timeMin=start.isoformat(),
            timeMax=end.isoformat(),
            singleEvents=True,
            orderBy="startTime",
            maxResults=500,
        ).execute()

        events = []
        for item in result.get("items", []):
            start_dt = _parse_dt(item.get("start", {}))
            end_dt = _parse_dt(item.get("end", {}))
            if start_dt is None or end_dt is None:
                continue
            events.append({
                "summary": item.get("summary", ""),
                "start_dt": start_dt,
                "end_dt": end_dt,
                "is_recurring": "recurringEventId" in item,
                "event_id": item.get("id", ""),
                "ical_uid": item.get("iCalUID", ""),
                "status": item.get("status", "confirmed"),
            })
        return events

    def find_event_by_ical_uid(self, uid: str, calendar_id: str = "primary") -> dict | None:
        """Return the Google Calendar event dict matching the given iCalUID, or None."""
        try:
            result = self._service.events().list(
                calendarId=calendar_id,
                iCalUID=uid,
                singleEvents=True,
                maxResults=1,
            ).execute()
            items = result.get("items", [])
            return items[0] if items else None
        except Exception as exc:
            logger.warning(
                "find_event_by_ical_uid failed (uid=%s): %s", uid, exc,
                extra={"phase": "calendar", "action": "find_event"},
            )
            return None

    def accept_event(
        self,
        event_id: str,
        attendee_email: str,
        calendar_id: str = "primary",
    ) -> None:
        """Accept a calendar invite by patching the candidate's attendee responseStatus."""
        try:
            self._service.events().patch(
                calendarId=calendar_id,
                eventId=event_id,
                body={"attendees": [{"email": attendee_email, "responseStatus": "accepted"}]},
            ).execute()
            logger.info(
                "Calendar invite accepted (event_id=%s)", event_id,
                extra={"phase": "calendar", "action": "accept_event"},
            )
        except Exception as exc:
            raise CalendarClientError(f"accept_event failed: {exc}") from exc
