"""
Career Junction job alert email adapter — Phase 5e.

Parses "Instant Job Alert" emails from CareerJunction
(sender: @comms.careerjunction.co.za) into Job objects.

Email format (plain text after HTML stripping):
    Job Agent Express
    Instant Job Alert
    Dear SAMUEL, a job has just been posted...

    South Africa
    Posted 07 Apr 2026 by Psybergate Pty Ltd
    R Undisclosed
    Contract Senior position
    Expires in 2 days
    Job 2635013 - PR000737

    [full JD text]

    Desired Skills:
     - Spring Framework
     - Spring Boot

    Apply: http://media.careerjunction.co.za/o-<tracking_redirect>
"""

from __future__ import annotations

import html as html_module
import logging
import re
from datetime import datetime, timezone

from envoy.discovery.schemas import Job
from envoy.email.adapters.base import BaseJobAlertAdapter, register_alert

logger = logging.getLogger("envoy.email.adapters.careerjunction")

_SENDER_DOMAIN = "@comms.careerjunction.co.za"
_BODY_FINGERPRINT_RE = re.compile(r"instant job alert", re.IGNORECASE)

# Field extraction patterns
_JOB_ID_RE = re.compile(r"\bJob\s+(\d+)", re.IGNORECASE)
_COMPANY_RE = re.compile(r"Posted[ \t]+\d{1,2}[ \t]+\w+[ \t]+\d{4}[ \t]+by[ \t]+([^<\n]+)", re.IGNORECASE)
_DATE_RE = re.compile(r"Posted\s+(\d{1,2}\s+\w+\s+\d{4})", re.IGNORECASE)
_LOCATION_RE = re.compile(r"^([A-Za-z][^\n]{2,50})(?:\n\s*)+Posted\s+\d", re.MULTILINE)
# (?<!\w) ensures we don't match "PR000737" or other ref numbers embedded in words
_SALARY_UNDISCLOSED_RE = re.compile(r"(?<!\w)R\s+Undisclosed", re.IGNORECASE)
_SALARY_RANGE_RE = re.compile(
    r"(?<!\w)R\s*(\d[\d\s,]*)(?:\s*-\s*R\s*(\d[\d\s,]*))?", re.IGNORECASE
)
_SKILLS_SECTION_RE = re.compile(
    r"Desired\s+Skills[:\s]*\n((?:[ \t]*[-•]\s*.+\n?)+)", re.IGNORECASE
)
_SKILL_ITEM_RE = re.compile(r"[-•]\s*(.+)")
_DESC_END_MARKERS = re.compile(r"\n\s*Desired\s+Skills", re.IGNORECASE)
_CONTRACT_TYPE_RE = re.compile(
    r"\b(Contract|Permanent|Part.?Time|Full.?Time|Freelance|Temporary|Internship)\b",
    re.IGNORECASE,
)
_SENIORITY_RE = re.compile(
    r"\b(Junior|Intermediate|Mid|Senior|Lead|Principal|Staff|Graduate|Intern)\b",
    re.IGNORECASE,
)


def _parse_alert_date(date_str: str) -> datetime | None:
    """Parse '07 Apr 2026' → UTC datetime."""
    try:
        dt = datetime.strptime(date_str.strip(), "%d %b %Y")
        return dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _parse_alert_salary(body: str) -> tuple[int | None, int | None, str]:
    """Return (salary_min, salary_max, currency)."""
    if _SALARY_UNDISCLOSED_RE.search(body):
        return None, None, "ZAR"
    m = _SALARY_RANGE_RE.search(body)
    if m:
        def _clean(s: str | None) -> int | None:
            if not s:
                return None
            try:
                return int(re.sub(r"[\s,]", "", s))
            except ValueError:
                return None
        return _clean(m.group(1)), _clean(m.group(2)), "ZAR"
    return None, None, "ZAR"


def _extract_alert_tags(body: str) -> list[str]:
    """Extract skills list plus contract/seniority signals as tags."""
    tags: list[str] = []
    skills_m = _SKILLS_SECTION_RE.search(body)
    if skills_m:
        for item in _SKILL_ITEM_RE.finditer(skills_m.group(1)):
            skill = item.group(1).strip()
            if skill:
                tags.append(skill)
    for m in _CONTRACT_TYPE_RE.finditer(body[:500]):
        val = m.group(1).lower()
        if val not in tags:
            tags.append(val)
    for m in _SENIORITY_RE.finditer(body[:500]):
        val = m.group(1).lower()
        if val not in tags:
            tags.append(val)
    return tags


def _extract_alert_description(body: str, job_id: str) -> str:
    """Extract the job description text from the email body."""
    # Description starts after the "Job {id} - {ref}" line
    start_re = re.compile(r"Job\s+" + re.escape(job_id) + r"[^\n]*\n+", re.IGNORECASE)
    start_m = start_re.search(body)
    if not start_m:
        return body.strip()
    desc_start = start_m.end()
    # Description ends at "Desired Skills:" section or end of body
    end_m = _DESC_END_MARKERS.search(body, desc_start)
    desc = body[desc_start: end_m.start() if end_m else len(body)]
    return desc.strip()


@register_alert
class CareerJunctionAlertAdapter(BaseJobAlertAdapter):
    """Parses Career Junction Instant Job Alert emails into Job objects."""

    name = "careerjunction_alert"

    def detect(self, sender: str, subject: str, body: str) -> bool:
        """Match on CJ transactional sender domain + instant alert fingerprint."""
        if _SENDER_DOMAIN not in sender.lower():
            return False
        # Secondary guard: confirm it's an alert, not another CJ transactional email
        return bool(
            _BODY_FINGERPRINT_RE.search(subject)
            or _BODY_FINGERPRINT_RE.search(body[:500])
        )

    def parse(self, headers: dict[str, str], body: str) -> Job | None:
        """Parse a CJ alert email. Returns None if the job ID cannot be found."""
        # Unescape HTML entities that survive stripping (e.g. &amp;, &lt;)
        body = html_module.unescape(body)

        job_id_m = _JOB_ID_RE.search(body)
        if not job_id_m:
            logger.debug("CareerJunctionAlertAdapter.parse: no job ID found in body")
            return None
        job_id = job_id_m.group(1)

        title = headers.get("subject", "").strip()
        if not title:
            logger.debug("CareerJunctionAlertAdapter.parse: empty subject/title")
            return None

        company_m = _COMPANY_RE.search(body)
        company_name = (company_m.group(1).strip() if company_m else "") or "Unknown"

        date_m = _DATE_RE.search(body)
        posted_at = _parse_alert_date(date_m.group(1)) if date_m else None

        location_m = _LOCATION_RE.search(body)
        location = location_m.group(1).strip() if location_m else None

        salary_min, salary_max, currency = _parse_alert_salary(body)

        tags = _extract_alert_tags(body)

        description = _extract_alert_description(body, job_id)

        apply_url = (
            f"https://www.careerjunction.co.za/application/apply-link/{job_id}"
        )
        url = f"https://www.careerjunction.co.za/job-{job_id}.aspx"

        return Job(
            external_id=f"careerjunction_{job_id}",
            source="careerjunction_alert",
            title=title,
            company_name=company_name,
            location=location,
            remote=False,
            salary_min=salary_min,
            salary_max=salary_max,
            currency=currency,
            description=description,
            apply_url=apply_url,
            url=url,
            tags=tags,
            posted_at=posted_at,
            raw={"job_id": job_id, "alert_adapter": "careerjunction"},
        )
