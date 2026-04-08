"""
Executive Placements job alert email adapter — Phase 5e extension.

Parses multi-job digest alert emails from Executive Placements
(sender: info@executiveplacements.com) into Job objects.

Email format:
    From:    Executive Placements Jobs <info@executiveplacements.com>
    Subject: Software engineer in Cape town Job Alert

    HTML body listing 20–30 jobs, each block:

        <A HREF='...&jobID={id}' target='_blank'>
            <FONT color='Blue'><STRONG>{title}</STRONG></FONT>
        </A>
        <BR>Location: {location}<BR>
        Salary: {salary_text}<BR>
        {description_snippet}<BR>
        <FONT color='Grey'>{relative_date}</FONT>
        <BR><BR><HR><BR>

EP never includes the actual client company name in the alert email — only in the
detail page. Company is hardcoded as "EP Recruiter" (same convention as the
discovery adapter). `parse_all()` is overridden instead of `parse()` because EP
sends multi-job digests rather than single-job alerts.
"""

from __future__ import annotations

import html as html_module
import logging
import re
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

from envoy.discovery.schemas import Job
from envoy.email.adapters.base import BaseJobAlertAdapter, register_alert

logger = logging.getLogger("envoy.email.adapters.executive_placements")

_SENDER_DOMAIN = "@executiveplacements.com"
_SUBJECT_FINGERPRINT_RE = re.compile(r"job\s+alert", re.IGNORECASE)

# Per-job block regex — matches every job listing in the HTML digest.
# Groups: (job_id, title, location, salary_text, desc_html, relative_date)
_JOB_BLOCK_RE = re.compile(
    r"HREF='[^']*&jobID=(\d+)[^']*'[^>]*>"       # group 1: job ID
    r"[^<]*(?:<[^>]+>)*([^<]+)(?:</[^>]+>)*</A>"  # group 2: title (inside nested tags)
    r"<BR>Location:\s*([^<]*)<BR>"                # group 3: location
    r"Salary:\s*([^<]*)<BR>"                      # group 4: salary text
    r"(.*?)"                                      # group 5: description snippet HTML
    r"<FONT color='Grey'>([^<]+)</FONT>",         # group 6: relative date string
    re.IGNORECASE | re.DOTALL,
)

_DAYS_AGO_RE = re.compile(r"(\d+)\s+day", re.IGNORECASE)
_MONTHS_AGO_RE = re.compile(r"(\d+)\s+month", re.IGNORECASE)

# Salary patterns — "up to R1.3 million pa", "R800 000 - R1 200 000", "R500000"
_SALARY_UP_TO_RE = re.compile(
    r"up\s+to\s+R\s*([\d\s,\.]+)(?:\s*million)?", re.IGNORECASE
)
_SALARY_RANGE_RE = re.compile(
    r"(?<!\w)R\s*([\d\s,]+)\s*-\s*R\s*([\d\s,]+)", re.IGNORECASE
)
_SALARY_SINGLE_RE = re.compile(r"(?<!\w)R\s*([\d\s,]+)", re.IGNORECASE)
_SALARY_MILLION_RE = re.compile(
    r"(?<!\w)R\s*([\d\.,]+)\s*million", re.IGNORECASE
)
_SALARY_IGNORE = re.compile(
    r"^\s*(market\s+related|negotiable|tbc|undisclosed|n/?a)?\s*$", re.IGNORECASE
)


def _clean_int(s: str) -> int | None:
    """Strip spaces, commas, decimal points from a numeric string → int."""
    try:
        return int(re.sub(r"[\s,]", "", s.split(".")[0]))
    except (ValueError, AttributeError):
        return None


def _parse_ep_salary(text: str) -> tuple[int | None, int | None, str]:
    """Parse EP salary text into (min, max, currency)."""
    text = text.strip()
    if not text or _SALARY_IGNORE.match(text):
        return None, None, "ZAR"

    # "up to R1.3 million pa"
    m = _SALARY_UP_TO_RE.search(text)
    if m:
        raw = m.group(1).strip()
        if "million" in text.lower():
            try:
                val = int(float(re.sub(r"[\s,]", "", raw)) * 1_000_000)
                return None, val, "ZAR"
            except ValueError:
                pass
        val = _clean_int(raw)
        return None, val, "ZAR"

    # "R X million"
    m = _SALARY_MILLION_RE.search(text)
    if m:
        try:
            val = int(float(re.sub(r"[\s,]", "", m.group(1))) * 1_000_000)
            return val, val, "ZAR"
        except ValueError:
            pass

    # "R MIN - R MAX"
    m = _SALARY_RANGE_RE.search(text)
    if m:
        return _clean_int(m.group(1)), _clean_int(m.group(2)), "ZAR"

    # "R X" single value
    m = _SALARY_SINGLE_RE.search(text)
    if m:
        val = _clean_int(m.group(1))
        return val, val, "ZAR"

    return None, None, "ZAR"


def _parse_ep_date(relative: str, email_date: datetime | None) -> datetime | None:
    """Convert relative date string → UTC datetime using the email's received date."""
    base = email_date or datetime.now(timezone.utc)
    relative = relative.strip().lower()

    if relative == "today":
        return base.replace(hour=0, minute=0, second=0, microsecond=0)

    m = _DAYS_AGO_RE.search(relative)
    if m:
        return (base - timedelta(days=int(m.group(1)))).replace(
            hour=0, minute=0, second=0, microsecond=0
        )

    m = _MONTHS_AGO_RE.search(relative)
    if m:
        return (base - timedelta(days=int(m.group(1)) * 30)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )

    return None


def _parse_email_date(received_at: str) -> datetime | None:
    """Parse RFC 2822 date header (e.g. '7 Apr 2026 16:21:25 -0400') → UTC datetime."""
    if not received_at:
        return None
    try:
        dt = parsedate_to_datetime(received_at)
        return dt.astimezone(timezone.utc)
    except Exception:
        return None


@register_alert
class ExecutivePlacementsAlertAdapter(BaseJobAlertAdapter):
    """Parses Executive Placements multi-job digest alert emails into Job objects."""

    name = "executiveplacements_alert"

    def detect(self, sender: str, subject: str, body: str) -> bool:
        """Match on EP sender domain + job-alert subject/body fingerprint."""
        if _SENDER_DOMAIN not in sender.lower():
            return False
        return bool(
            _SUBJECT_FINGERPRINT_RE.search(subject)
            or _SUBJECT_FINGERPRINT_RE.search(body[:300])
        )

    def parse(self, headers: dict[str, str], body: str) -> Job | None:
        """Not used directly — EP digests contain multiple jobs; use parse_all()."""
        jobs = self.parse_all(headers, body)
        return jobs[0] if jobs else None

    def parse_all(self, headers: dict[str, str], body: str) -> list[Job]:
        """Parse all job listings from an EP digest email."""
        body = html_module.unescape(body)
        email_date = _parse_email_date(headers.get("received_at", ""))

        jobs: list[Job] = []
        seen_ids: set[str] = set()

        for m in _JOB_BLOCK_RE.finditer(body):
            job_id, title_raw, location_raw, salary_raw, desc_html, date_raw = m.groups()

            if job_id in seen_ids:
                continue
            seen_ids.add(job_id)

            title = re.sub(r"\s+", " ", title_raw).strip()
            if not title:
                continue

            location = location_raw.strip() or None
            salary_min, salary_max, currency = _parse_ep_salary(salary_raw)

            # Strip HTML tags from description snippet
            description = re.sub(r"<[^>]+>", " ", desc_html)
            description = re.sub(r"\s+", " ", html_module.unescape(description)).strip()

            posted_at = _parse_ep_date(date_raw, email_date)

            jobs.append(
                Job(
                    external_id=f"ep_{job_id}",
                    source="executiveplacements_alert",
                    title=title,
                    company_name="EP Recruiter",
                    location=location,
                    remote=False,
                    salary_min=salary_min,
                    salary_max=salary_max,
                    currency=currency,
                    description=description,
                    apply_url=f"https://www.executiveplacements.com/cvs.asp?jobID={job_id}",
                    url=f"https://www.executiveplacements.com/display_Job_details_full.asp?jobID={job_id}",
                    posted_at=posted_at,
                    raw={"job_id": job_id, "alert_adapter": "executive_placements"},
                )
            )

        if not jobs:
            logger.debug(
                "ExecutivePlacementsAlertAdapter.parse_all: no job blocks found in body"
            )

        return jobs
