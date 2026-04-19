"""Shared scheduling context builder for outreach reply drafters."""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.calendar.scheduling_advisor import SchedulingAdvisor

logger = logging.getLogger("envoy.email.scheduling_helper")

# Matches scheduling intent in raw email body — used as a keyword fallback when
# the LLM is unavailable, mirroring the post-LLM regex checks in the drafters.
SCHEDULING_RE = re.compile(
    r"\bwhen are you (free|available)\b"
    r"|\bare you (free|available)\b"
    r"|\bschedule (a |)call\b"
    r"|\bjump on a call\b"
    r"|\bbook (a |)time\b"
    r"|\blet'?s (chat|talk|meet|connect)\b"
    r"|\bwhat time(s)? work\b"
    r"|\bpick a time\b"
    r"|\bcalendar(ly)?\b",
    re.IGNORECASE,
)


def build_scheduling_context(
    analysis: dict,
    scheduling_advisor: "SchedulingAdvisor",
) -> dict | None:
    """Compute scheduling context from analysis signals and calendar availability.

    Handles two scenarios:
      A. They ask "what times work?" (wants_to_schedule=True, no proposed_slots)
         → find_slots() and suggest available windows
      C. They propose specific times (proposed_slots non-empty)
         → check each slot; confirm first free one, or suggest alternatives

    Returns a dict with keys: mode, suggested_slots | confirmed_label.
    Returns None if scheduling is not relevant or calendar is unavailable.
    """
    from datetime import datetime, timedelta

    proposed_slots = analysis.get("proposed_slots") or []
    wants_to_schedule = analysis.get("wants_to_schedule", False)
    duration = analysis.get("interview_duration_minutes") or None

    if proposed_slots:
        confirmed_label = None
        for ps in proposed_slots:
            iso = ps.get("iso_datetime", "")
            if not iso:
                continue
            try:
                start_dt = datetime.fromisoformat(iso)
                if start_dt.tzinfo is None:
                    from datetime import timezone
                    start_dt = start_dt.replace(tzinfo=timezone.utc)
                dur = ps.get("duration_minutes") or duration or 60
                end_dt = start_dt + timedelta(minutes=int(dur))
                is_free, _ = scheduling_advisor.check_slot(start_dt, end_dt)
                if is_free:
                    import zoneinfo
                    tz = zoneinfo.ZoneInfo("Africa/Johannesburg")
                    local = start_dt.astimezone(tz)
                    confirmed_label = local.strftime("%A %-d %b at %H:%M SAST")
                    break
            except Exception as exc:
                logger.debug("check_slot failed for proposed slot: %s", exc)
        if confirmed_label:
            return {"mode": "confirm_slot", "confirmed_label": confirmed_label}
        try:
            slots = scheduling_advisor.find_slots(
                duration_minutes=int(duration) if duration else None
            )
            if slots:
                return {"mode": "suggest_slots", "suggested_slots": slots}
        except Exception as exc:
            logger.warning("find_slots failed: %s", exc)
        return None

    if wants_to_schedule:
        try:
            slots = scheduling_advisor.find_slots(
                duration_minutes=int(duration) if duration else None
            )
            if slots:
                return {"mode": "suggest_slots", "suggested_slots": slots}
        except Exception as exc:
            logger.warning("find_slots failed: %s", exc)

    return None
