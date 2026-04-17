"""
Scheduling advisor — finds available interview slots from Google Calendar.

Rules enforced:
  - No same-day slots (relative to today in the candidate's timezone)
  - Weekdays only (Mon–Fri)
  - Working hours: configurable (default 09:00–17:30 SAST)
  - Two windows per day: morning (09:00–12:30) and afternoon (14:00–17:30)
  - Max one interview slot selected per window per day
  - No conflicts with existing calendar events
  - Eating-time events detected from recurring calendar events (food emoji / keywords)
    and blocked on every day automatically
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.calendar.client import GoogleCalendarClient
    from envoy.config import SchedulingConfig

logger = logging.getLogger("envoy.calendar.scheduling_advisor")

_EATING_KEYWORDS = frozenset({"lunch", "dinner", "breakfast", "brunch", "food", "meal"})
_EATING_EMOJI = {"🍜", "🍽️", "🥗", "🍱", "🥘", "🍛", "🍝", "🫕"}


@dataclass
class SlotSuggestion:
    date: date
    start: time
    end: time
    window: str        # "morning" | "afternoon"
    sast_label: str    # "Wed 23 Apr 10:00 SAST"
    utc_label: str     # "(08:00 UTC)"

    def to_dict(self) -> dict:
        return {
            "date": self.date.isoformat(),
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "window": self.window,
            "sast_label": self.sast_label,
            "utc_label": self.utc_label,
        }


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _parse_time(t: str) -> time:
    h, m = t.split(":")
    return time(int(h), int(m))


def _is_eating_event(summary: str) -> bool:
    if any(emoji in summary for emoji in _EATING_EMOJI):
        return True
    return any(kw in summary.lower() for kw in _EATING_KEYWORDS)


def _add_minutes(t: time, minutes: int) -> time:
    dt = datetime.combine(date.today(), t) + timedelta(minutes=minutes)
    return dt.time()


def _find_slot(
    busy: list[tuple[time, time]],
    win_start: time,
    win_end: time,
    duration_minutes: int,
) -> tuple[time, time] | None:
    """Find the first 30-minute-boundary slot of duration_minutes within the window."""
    # Start from win_start, advance in 30-min steps
    candidate = win_start
    # Snap to 30-min boundary if not already on one
    if candidate.minute not in (0, 30):
        candidate = _parse_time(
            f"{candidate.hour}:{'30' if candidate.minute < 30 else '00'}"
        )
        if candidate.minute == 0 and candidate.hour < 23:
            candidate = time(candidate.hour + (0 if candidate.minute == 0 else 1), 0)

    win_end_as_minutes = win_end.hour * 60 + win_end.minute

    while True:
        start_minutes = candidate.hour * 60 + candidate.minute
        end_minutes = start_minutes + duration_minutes
        if end_minutes > win_end_as_minutes:
            return None

        slot_end = time(end_minutes // 60, end_minutes % 60)

        overlap = any(
            not (slot_end <= b_start or candidate >= b_end)
            for b_start, b_end in busy
        )
        if not overlap:
            return candidate, slot_end

        # Advance 30 min
        next_minutes = start_minutes + 30
        if next_minutes + duration_minutes > win_end_as_minutes:
            return None
        candidate = time(next_minutes // 60, next_minutes % 60)


# ---------------------------------------------------------------------------
# SchedulingAdvisor
# ---------------------------------------------------------------------------


class SchedulingAdvisor:
    """Derives available interview slots from Google Calendar.

    Args:
        calendar_client: Authenticated GoogleCalendarClient.
        config:          SchedulingConfig (or None for defaults).
    """

    def __init__(
        self,
        calendar_client: "GoogleCalendarClient",
        config: "SchedulingConfig | None" = None,
    ) -> None:
        self._client = calendar_client
        self._config = config

    # ------------------------------------------------------------------
    # Config helpers
    # ------------------------------------------------------------------

    @property
    def _tz(self):  # type: ignore[return]
        import zoneinfo
        tz_name = self._config.timezone if self._config else "Africa/Johannesburg"
        return zoneinfo.ZoneInfo(tz_name)

    @property
    def _duration_minutes(self) -> int:
        return self._config.slot_duration_minutes if self._config else 60

    @property
    def _slots_to_offer(self) -> int:
        return self._config.slots_to_offer if self._config else 3

    def _window_boundaries(self) -> tuple[time, time, time, time]:
        """Returns (working_start, morning_end, afternoon_start, working_end)."""
        if self._config:
            return (
                _parse_time(self._config.working_hours_start),
                _parse_time(self._config.morning_window_end),
                _parse_time(self._config.afternoon_window_start),
                _parse_time(self._config.working_hours_end),
            )
        return (
            _parse_time("09:00"),
            _parse_time("12:30"),
            _parse_time("14:00"),
            _parse_time("17:30"),
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def find_slots(
        self,
        n: int | None = None,
        from_date: date | None = None,
        duration_minutes: int | None = None,
    ) -> list[SlotSuggestion]:
        """Find n available interview slots starting from from_date+1.

        Fetches calendar events once for the search window (up to 15 days ahead)
        and then iterates over candidate days without further API calls.
        """
        tz = self._tz
        n = n if n is not None else self._slots_to_offer
        duration = duration_minutes or self._duration_minutes

        today = from_date or datetime.now(tz).date()
        search_start = today + timedelta(days=1)
        search_end = today + timedelta(days=15)

        fetch_start = datetime(search_start.year, search_start.month, search_start.day, tzinfo=tz)
        fetch_end = datetime(search_end.year, search_end.month, search_end.day, 23, 59, tzinfo=tz)

        try:
            all_events = self._client.list_events(fetch_start, fetch_end)
        except Exception as exc:
            logger.warning(
                "Calendar fetch failed in find_slots: %s", exc,
                extra={"phase": "scheduling", "action": "find_slots"},
            )
            return []

        busy_map, recurring_eating = self._build_busy_map(all_events, tz)
        working_start, morning_end, afternoon_start, working_end = self._window_boundaries()
        windows = [
            ("morning", working_start, morning_end),
            ("afternoon", afternoon_start, working_end),
        ]

        slots: list[SlotSuggestion] = []
        selected_per_day: dict[date, set[str]] = {}
        current = search_start

        while len(slots) < n and current < search_end:
            if current.weekday() < 5:  # Mon–Fri only
                day_busy = list(busy_map.get(current, []))
                day_busy.extend(recurring_eating)

                for win_name, win_start, win_end in windows:
                    if win_name in selected_per_day.get(current, set()):
                        continue

                    gap = _find_slot(day_busy, win_start, win_end, duration)
                    if gap is not None:
                        slot_start, slot_end = gap
                        slot_start_dt = datetime(
                            current.year, current.month, current.day,
                            slot_start.hour, slot_start.minute, tzinfo=tz,
                        )
                        sast_label = slot_start_dt.strftime("%-d %b %H:%M SAST")
                        # Prepend abbreviated weekday
                        sast_label = slot_start_dt.strftime("%a") + " " + sast_label
                        utc_str = slot_start_dt.astimezone(timezone.utc).strftime("%H:%M UTC")
                        utc_label = f"({utc_str})"

                        slots.append(SlotSuggestion(
                            date=current,
                            start=slot_start,
                            end=slot_end,
                            window=win_name,
                            sast_label=sast_label,
                            utc_label=utc_label,
                        ))
                        selected_per_day.setdefault(current, set()).add(win_name)

                        if len(slots) >= n:
                            break

            current += timedelta(days=1)

        return slots

    def check_slot(
        self,
        start: datetime,
        end: datetime,
    ) -> tuple[bool, str | None]:
        """Check whether a proposed slot is available.

        Returns (is_free, conflict_reason). conflict_reason is None when free.
        Fails open (returns True) on calendar API errors so transient failures
        don't silently block invite acceptance.
        """
        tz = self._tz
        local_start = start.astimezone(tz)
        local_end = end.astimezone(tz)

        today = datetime.now(tz).date()
        if local_start.date() == today:
            return False, "slot is today (same-day interviews not allowed)"

        if local_start.weekday() >= 5:
            return False, f"slot falls on a weekend ({local_start.strftime('%A')})"

        working_start, _, _, working_end = self._window_boundaries()
        if local_start.time() < working_start or local_end.time() > working_end:
            return False, "slot is outside working hours"

        day_start = datetime(
            local_start.year, local_start.month, local_start.day, tzinfo=tz
        )
        day_end = day_start + timedelta(days=1)

        try:
            events = self._client.list_events(day_start, day_end)
        except Exception as exc:
            logger.warning(
                "Calendar fetch failed in check_slot: %s", exc,
                extra={"phase": "scheduling", "action": "check_slot"},
            )
            return True, None  # Fail open

        for event in events:
            ev_start = event["start_dt"].astimezone(tz)
            ev_end = event["end_dt"].astimezone(tz)
            if not (local_end <= ev_start or local_start >= ev_end):
                summary = event.get("summary") or "busy"
                return False, f"conflicts with '{summary}'"

        return True, None

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    @staticmethod
    def _build_busy_map(
        events: list[dict],
        tz,
    ) -> tuple[dict[date, list[tuple[time, time]]], list[tuple[time, time]]]:
        """Build a {date: [(start_time, end_time)]} busy map.

        Blocking rules:
        - Non-recurring events are always blocked (specific external commitments).
        - Recurring eating events (🍜 🍽️ etc.) are blocked on every day.
        - All other recurring events are treated as interruptible personal time
          blocks (Deep Work, Afternoon Work, Morning Walk etc.) and NOT blocked.
        """
        busy_map: dict[date, list[tuple[time, time]]] = {}
        eating_seen: set[tuple[time, time]] = set()
        recurring_eating: list[tuple[time, time]] = []

        for event in events:
            ev_start = event["start_dt"].astimezone(tz)
            ev_end = event["end_dt"].astimezone(tz)
            ev_date = ev_start.date()
            interval = (ev_start.time(), ev_end.time())
            is_recurring = event.get("is_recurring", False)
            summary = event.get("summary", "")

            if is_recurring:
                if _is_eating_event(summary):
                    if interval not in eating_seen:
                        eating_seen.add(interval)
                        recurring_eating.append(interval)
                # All other recurring events are interruptible — skip
            else:
                # Non-recurring: specific commitment — block it
                busy_map.setdefault(ev_date, []).append(interval)

        return busy_map, recurring_eating
