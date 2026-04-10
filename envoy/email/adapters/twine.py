"""
Twine job alert email adapter — Phase 5e extension.

Parses job notification emails from Twine (no-reply@twinehq.com) into Job objects.
Each email contains 1 featured job + up to 4 recommended jobs — all returned by
parse_all() (multi-job digest, same pattern as ExecutivePlacementsAlertAdapter).

Email format:
    From:    Twine Team <no-reply@twinehq.com>
    Subject: 💼 New Full Stack Developer Opportunity: Flutter & Laravel Developer [Searching]

    HTML body with 5 job cards. Each card links to a redirect URL that encodes
    the real Twine project URL:

        href="https://redirect.twinehq.com/CL0/
              https:%2F%2Fwww.twine.net%2Fprojects%2F{id}-{slug}..."

    Per-job plain-text block (after stripping HTML tags):

        {Title}
        {Role category}
        💰 $5000          ← optional budget
        🌎 Remote
        ⏱️ More than a week   ← optional duration
        Beginner / Junior / Mid-level / Senior / Expert
        {Description snippet}...

Project IDs are 6-char base-62 slugs (e.g. b9f6d0). These match the collab_id
used by the Twine discovery adapter's external_id ("twine_{id}"), enabling
cross-source dedup via upsert_job.

Note: the email does not expose whether the job uses Twine's native Easy Apply
or redirects to an external ATS. apply_url is set to the project page URL
(twine.net/projects/{id}-{slug}). If the discovery adapter later processes the
same job via the API, the apply_url will be upgraded to the correct ATS path.
"""

from __future__ import annotations

import html as html_module
import logging
import re
from email.utils import parsedate_to_datetime
from datetime import datetime, timezone

from envoy.discovery.schemas import Job
from envoy.email.adapters.base import BaseJobAlertAdapter, register_alert

logger = logging.getLogger("envoy.email.adapters.twine")

_SENDER_DOMAIN = "@twinehq.com"

# Matches anchor href containing an encoded Twine project URL (via redirect wrapper).
# Group 1: full href value   Group 2: project ID (6-char base-62)
_PROJECT_ANCHOR_RE = re.compile(
    r'<a\b[^>]*href=["\']([^"\']*projects(?:%2F|/)([a-z0-9]+)-[^"\']*)["\'][^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)

# Budget: 💰 $5000 or 💰 £1000 (appears in stripped plain text)
_BUDGET_RE = re.compile(r"[\U0001F4B0]\s*[$£€]\s*(\d[\d,]*)", re.UNICODE)

# Duration: ⏱ or ⏱️ followed by text
_DURATION_RE = re.compile(r"[\u23F1][\uFE0F]?\s*(.+?)(?:\s*\n|$)", re.UNICODE)

# Lines that are metadata noise, not description prose
_METADATA_LINE_RE = re.compile(
    r"^("
    r"\U0001F30E.*"                          # 🌎 Remote
    r"|[\u23F1].*"                           # ⏱ duration
    r"|[\U0001F4B0].*"                       # 💰 budget
    r"|Beginner|Junior|Mid.level.*|Intermediate|Senior|Expert"
    r"|Why you.re matched.*"
    r"|You listed.*"
    r"|Apply\s*$"
    r"|now\s*$"
    r"|Client:.*"
    r"|Contract:.*"
    r"|Job Description\s*$"
    r"|-{3,}"                                # horizontal rules
    r")$",
    re.IGNORECASE | re.UNICODE,
)


def _strip_tags(html: str) -> str:
    """Strip HTML tags, decode entities, collapse whitespace."""
    text = re.sub(r"<[^>]+>", " ", html)
    text = html_module.unescape(text)
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _parse_received_at(headers: dict[str, str]) -> datetime:
    """Parse the received_at header into a UTC datetime, falling back to now."""
    raw = headers.get("received_at", "")
    if raw:
        try:
            return parsedate_to_datetime(raw).astimezone(timezone.utc)
        except Exception:
            pass
    return datetime.now(tz=timezone.utc)


def _extract_project_jobs(body: str, received_at: datetime) -> list[Job]:
    """
    Extract all job cards from the Twine HTML email body.

    Strategy:
      1. Walk all <a> tags whose href encodes a twine.net/projects/{id} URL.
      2. Collect (project_id, title) in order, deduplicating by project_id.
      3. Strip the full HTML body to plain text.
      4. For each project, locate its title in the plain text and parse the
         following lines for budget, duration, and description.
    """
    # ── Step 1: Extract (project_id, title) pairs from anchor tags ──────────
    id_title: list[tuple[str, str]] = []
    seen_ids: set[str] = set()

    for m in _PROJECT_ANCHOR_RE.finditer(body):
        project_id = m.group(2).lower()
        if project_id in seen_ids:
            continue
        seen_ids.add(project_id)

        raw_anchor = m.group(3)
        title = re.sub(r"<[^>]+>", " ", raw_anchor).strip()
        title = html_module.unescape(re.sub(r"\s+", " ", title)).strip()
        if title and len(title) >= 3:
            id_title.append((project_id, title))

    if not id_title:
        logger.debug("TwineAlertAdapter: no project IDs found in HTML body")
        return []

    # ── Step 2: Strip HTML to plain text ────────────────────────────────────
    plain = _strip_tags(body)

    # ── Step 3: Build Job objects ────────────────────────────────────────────
    jobs: list[Job] = []
    for project_id, title in id_title:
        # Find the title occurrence in the plain text
        # Try exact match first, then case-insensitive, then truncated (30 chars)
        for pattern in (
            re.escape(title),
            re.escape(title[:40]) if len(title) > 40 else None,
        ):
            if pattern is None:
                continue
            m2 = re.search(pattern, plain, re.IGNORECASE)
            if m2:
                break
        else:
            logger.debug(
                "TwineAlertAdapter: title not found in plain text for id=%s title=%r",
                project_id,
                title,
            )
            # Still create the job with minimal data
            m2 = None

        block = ""
        if m2:
            block_start = m2.end()
            # Block ends at next "Apply / now" marker or next title or 700 chars
            next_title_candidates = [t for _, t in id_title if t != title]
            end_patterns = [r"Why you.re matched", r"Apply\s*\nnow"]
            for nt in next_title_candidates:
                end_patterns.append(re.escape(nt[:30]))
            end_re = re.compile("|".join(end_patterns), re.IGNORECASE)
            end_m = end_re.search(plain, block_start)
            block_end = end_m.start() if end_m else min(block_start + 700, len(plain))
            block = plain[block_start:block_end]

        # Budget
        budget_m = _BUDGET_RE.search(block) if block else None
        budget: int | None = None
        if budget_m:
            try:
                budget = int(re.sub(r"[,\s]", "", budget_m.group(1)))
            except ValueError:
                pass

        # Duration
        dur_m = _DURATION_RE.search(block) if block else None
        duration: str | None = dur_m.group(1).strip() if dur_m else None

        # Description: first substantive non-metadata line(s) in the block
        description_parts: list[str] = []
        if block:
            for line in block.splitlines():
                line = line.strip()
                # Strip leading colon that appears in the preheader sentence pattern
                # "Title: We are looking for..." → "We are looking for..."
                line = line.lstrip(": ").strip()
                if not line:
                    continue
                if _METADATA_LINE_RE.match(line):
                    continue
                # Require ≥ 40 chars — filters role category lines ("Full Stack Developer")
                # while keeping genuine description sentences
                if len(line) >= 40:
                    description_parts.append(line)
                    if len(" ".join(description_parts)) >= 200:
                        break

        description = " ".join(description_parts).strip() or f"Twine job: {title}"

        # Reconstruct slug from first redirect href for this project
        slug = project_id  # fallback
        href_m = re.search(
            r'projects(?:%2F|/)' + re.escape(project_id) + r'-([^%"\'&?\s]+)',
            body,
            re.IGNORECASE,
        )
        if href_m:
            slug = f"{project_id}-{urllib_unquote(href_m.group(1))}"

        project_url = f"https://www.twine.net/projects/{slug}"
        apply_url = project_url

        raw: dict = {
            "project_id": project_id,
            "alert_adapter": "twine",
        }
        if duration:
            raw["duration"] = duration
        if budget is not None:
            raw["budget_gbp"] = budget

        jobs.append(
            Job(
                external_id=f"twine_{project_id}",
                source="twine_alert",
                title=title,
                company_name="Twine Client",  # Twine hides client identity
                description=description,
                apply_url=apply_url,
                url=project_url,
                remote=True,
                role_type="contract",
                salary_min=budget,
                salary_max=budget,
                currency="GBP",
                posted_at=received_at,
                raw=raw,
            )
        )

    return jobs


def urllib_unquote(s: str) -> str:
    """URL-decode a string (handles %2F etc.)."""
    try:
        import urllib.parse
        return urllib.parse.unquote(s)
    except Exception:
        return s


@register_alert
class TwineAlertAdapter(BaseJobAlertAdapter):
    """Parses Twine job notification emails into Job objects.

    Each Twine alert email contains 1 featured job + up to 4 recommended jobs.
    parse_all() is overridden to extract all 5. parse() delegates to parse_all()
    and returns the first result (satisfies the ABC contract).
    """

    name = "twine_alert"

    def detect(self, sender: str, subject: str, body: str) -> bool:
        return _SENDER_DOMAIN in sender.lower()

    def parse(self, headers: dict[str, str], body: str) -> Job | None:
        jobs = self.parse_all(headers, body)
        return jobs[0] if jobs else None

    def parse_all(self, headers: dict[str, str], body: str) -> list[Job]:
        received_at = _parse_received_at(headers)
        try:
            jobs = _extract_project_jobs(body, received_at)
            logger.info(
                "TwineAlertAdapter: parsed %d job(s) from alert email",
                len(jobs),
                extra={"phase": "twine_alert", "action": "parsed", "count": len(jobs)},
            )
            return jobs
        except Exception as exc:
            logger.warning(
                "TwineAlertAdapter.parse_all failed: %s",
                exc,
                extra={"phase": "twine_alert", "action": "parse_error"},
                exc_info=True,
            )
            return []
