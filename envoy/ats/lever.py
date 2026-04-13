"""
Lever ATS adapter.

Scrapes application form questions from jobs.lever.co using httpx + BeautifulSoup.
No authentication required.

get_form():  GET https://jobs.lever.co/{slug}/{posting-id}/apply
             Returns a FormSpec with standard + custom screening questions.

Bot detection: raises ATSBlockedError on HTTP 403/429 or Cloudflare challenge.
"""

from __future__ import annotations

import json
import logging
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup

from envoy.ats.base import ATSAdapter, ATSBlockedError
from envoy.ats.schemas import (
    ApplicationResult,
    FilledForm,
    FormQuestion,
    FormSpec,
    QuestionOption,
)

logger = logging.getLogger("envoy.ats.lever")

_TIMEOUT = 20.0
_MAX_RETRIES = 3
_RETRY_BACKOFF = [1.0, 2.0, 4.0]

# Standard fields present on every Lever application form.
# Defined here so they are always included in the FormSpec regardless of
# whether they appear explicitly in the scraped HTML (Lever renders them
# outside the generic application-question containers).
# Only 'resume' is excluded — it is handled as a file upload in submit().
_STANDARD_QUESTIONS: list[FormQuestion] = [
    FormQuestion(name="name",            label="Full Name",       field_type="input_text", required=True),
    FormQuestion(name="email",           label="Email",           field_type="input_text", required=True),
    FormQuestion(name="phone",           label="Phone",           field_type="input_text", required=False),
    FormQuestion(name="org",             label="Current Company", field_type="input_text", required=False),
    FormQuestion(name="urls[LinkedIn]",  label="LinkedIn",        field_type="input_text", required=False),
    FormQuestion(name="urls[GitHub]",    label="GitHub",          field_type="input_text", required=False),
    FormQuestion(name="urls[Portfolio]", label="Portfolio",       field_type="input_text", required=False),
]

# Field names to skip when scraping custom questions — handled separately.
_SKIP_NAMES = {"resume", "resume-upload"}

# HTML element types that indicate file upload — skip in form spec.
_FILE_INPUT_TYPES = {"file"}

# Cloudflare challenge indicators in page title or body.
_CF_INDICATORS = {"just a moment", "checking your browser", "cf-challenge", "attention required"}


class LeverATSAdapter(ATSAdapter):
    """ATS adapter for Lever job boards.

    Scrapes the apply form HTML for custom questions (standard questions are
    hard-coded). Submits via multipart POST to the same URL.
    """

    can_auto_submit = True
    source_name = "lever"

    def detect(self, apply_url: str) -> bool:
        return "jobs.lever.co" in apply_url

    def get_form(self, job: dict) -> FormSpec:
        """Scrape the Lever apply page and return a FormSpec.

        Standard questions are always included. Custom questions are parsed
        from ``div.application-question`` elements in the apply page HTML.
        Hidden form fields (including any CSRF tokens) are captured in
        board_token as JSON so submit() can replay them without a second GET.
        """
        apply_url = job.get("apply_url", "")
        slug, posting_id = _parse_apply_url(apply_url)
        fetch_url = f"https://jobs.lever.co/{slug}/{posting_id}/apply"

        response = _fetch_with_retry(fetch_url)

        # --- Bot detection ---
        _check_blocked(response, fetch_url)

        soup = BeautifulSoup(response.text, "html.parser")

        # Start with the always-present standard fields.
        questions: list[FormQuestion] = list(_STANDARD_QUESTIONS)

        # Parse custom questions from the apply page.
        for div in soup.select("div.application-question"):
            q = _parse_question_div(div)
            if q is not None:
                questions.append(q)

        # Capture hidden fields (CSRF token etc.) for submit()
        hidden: dict[str, str] = {
            inp["name"]: inp.get("value", "")
            for inp in soup.find_all("input", type="hidden")
            if inp.get("name")
        }

        job_id = job.get("id") or abs(hash(posting_id)) % (2**31 - 1)

        board_token = json.dumps({
            "slug":       slug,
            "posting_id": posting_id,
            "hidden":     hidden,
        })

        return FormSpec(
            job_id=int(job_id),
            ats_type="lever",
            board_token=board_token,
            questions=questions,
        )

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Submit a completed Lever application via multipart POST.

        Uses the slug, posting_id, and hidden fields captured in get_form().
        """
        try:
            token = json.loads(filled_form.form_spec.board_token or "{}")
        except (json.JSONDecodeError, AttributeError):
            token = {}

        slug = token.get("slug", "")
        posting_id = token.get("posting_id", "")
        hidden: dict[str, str] = token.get("hidden", {})

        if not slug or not posting_id:
            return ApplicationResult(
                success=False,
                notes=f"Cannot reconstruct Lever URL — board_token={filled_form.form_spec.board_token!r}",
            )

        post_url = f"https://jobs.lever.co/{slug}/{posting_id}/apply"
        resume_path = filled_form.resume_path

        # Merge hidden fields (lowest priority) with resolved answers
        answers = {a.name: str(a.value) for a in filled_form.answers}
        data = {**hidden, **answers}

        try:
            if resume_path and Path(resume_path).is_file():
                with open(resume_path, "rb") as fh:
                    r = httpx.post(
                        post_url,
                        data=data,
                        files={"resume": (Path(resume_path).name, fh, "application/pdf")},
                        timeout=30.0,
                        follow_redirects=True,
                    )
            else:
                r = httpx.post(post_url, data=data, timeout=30.0, follow_redirects=True)

            if r.status_code in (403, 429):
                raise ATSBlockedError(
                    f"Lever blocked POST {post_url}: HTTP {r.status_code}"
                )

            # Lever redirects to /apply/thanks or returns 200 with a thank-you page
            success = (
                "thank" in str(r.url).lower()
                or "thank" in r.text.lower()
                or r.status_code == 302
            )

            if success:
                logger.info(
                    "LeverATSAdapter: submitted job_id=%s slug=%s posting_id=%s",
                    job.get("id"),
                    slug,
                    posting_id,
                    extra={"phase": "ats", "action": "submit", "slug": slug},
                )
                return ApplicationResult(success=True)
            else:
                return ApplicationResult(
                    success=False,
                    notes=f"Lever POST returned HTTP {r.status_code} with no thank-you signal",
                )

        except ATSBlockedError:
            raise
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            raise ATSBlockedError(f"Lever: network error during submit: {exc}") from exc
        except Exception as exc:
            logger.warning(
                "LeverATSAdapter.submit: unexpected error for job_id=%s: %s",
                job.get("id"),
                exc,
                extra={"phase": "ats", "action": "submit_error"},
                exc_info=True,
            )
            return ApplicationResult(success=False, notes=str(exc))



# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _parse_apply_url(apply_url: str) -> tuple[str, str]:
    """Extract (slug, posting_id) from a Lever apply URL.

    Handles both:
        https://jobs.lever.co/{slug}/{posting-id}
        https://jobs.lever.co/{slug}/{posting-id}/apply
    """
    parsed = urlparse(apply_url)
    segments = [s for s in parsed.path.split("/") if s and s != "apply"]
    if len(segments) >= 2:
        return segments[0], segments[1]
    raise ValueError(f"Cannot parse Lever apply URL: {apply_url!r}")


def _fetch_with_retry(url: str) -> httpx.Response:
    """GET with 3-attempt exponential backoff. Raises on exhaustion."""
    for attempt, backoff in enumerate(_RETRY_BACKOFF, start=1):
        try:
            response = httpx.get(url, timeout=_TIMEOUT, follow_redirects=True)
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as exc:
            status = exc.response.status_code
            if status in (403, 429):
                raise ATSBlockedError(
                    f"Lever blocked GET {url!r}: HTTP {status}"
                ) from exc
            logger.warning(
                "Lever GET %r HTTP %d (attempt %d/%d)",
                url, status, attempt, _MAX_RETRIES,
                extra={"phase": "ats", "action": "http_error"},
            )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)
            else:
                raise
        except httpx.RequestError as exc:
            logger.warning(
                "Lever GET %r request error: %s (attempt %d/%d)",
                url, exc, attempt, _MAX_RETRIES,
                extra={"phase": "ats", "action": "request_error"},
            )
            if attempt < _MAX_RETRIES:
                time.sleep(backoff)
            else:
                raise

    raise RuntimeError(f"Lever: exhausted retries for GET {url!r}")


def _check_blocked(response: httpx.Response, url: str) -> None:
    """Raise ATSBlockedError if the response looks like a bot-detection page."""
    body_lower = response.text[:2000].lower()
    if any(indicator in body_lower for indicator in _CF_INDICATORS):
        raise ATSBlockedError(f"Lever Cloudflare challenge detected at {url!r}")


def _parse_question_div(div) -> FormQuestion | None:
    """Parse a single ``div.application-question`` into a FormQuestion.

    Returns None if the div cannot be parsed or represents a field that
    should be skipped (file uploads, name-less elements).
    """
    try:
        label_el = div.find("label")
        if label_el:
            # Extract only the direct text nodes of the label — Lever's EEO section
            # wraps <select> inside <label>, so get_text() would include option text.
            # find_all(string=True, recursive=False) returns only direct text nodes.
            from bs4 import NavigableString
            direct_text = " ".join(
                s.strip() for s in label_el.children
                if isinstance(s, NavigableString) and s.strip()
            )
            label = direct_text or label_el.get_text(separator=" ", strip=True).split()[0]
        else:
            label = ""
        if not label:
            return None

        el = div.find(["input", "textarea", "select"])
        if el is None:
            return None

        name = el.get("name", "").strip()
        if not name or name in _SKIP_NAMES:
            return None

        tag = el.name
        input_type = el.get("type", "text").lower()

        if input_type in _FILE_INPUT_TYPES:
            return None  # resume and other file uploads handled separately

        # Determine field_type using the same taxonomy as Greenhouse.
        if tag == "textarea":
            field_type = "textarea"
        elif tag == "select":
            field_type = "multi_value_single_select"
        elif input_type == "checkbox":
            field_type = "multi_value_multi_select"
        elif input_type == "radio":
            field_type = "multi_value_single_select"
        else:
            field_type = "input_text"

        # required: aria-required attribute or a visible asterisk in the label
        required = (
            el.get("aria-required") == "true"
            or el.has_attr("required")
            or "*" in label
            or (label_el is not None and label_el.find("span", class_="required") is not None)
        )

        # Collect options for select/radio/checkbox fields.
        options: list[QuestionOption] = []
        if field_type in ("multi_value_single_select", "multi_value_multi_select"):
            if tag == "select":
                for opt in el.find_all("option"):
                    val = opt.get("value", "").strip()
                    text = opt.get_text(strip=True)
                    if val:  # skip placeholder options with empty value
                        options.append(QuestionOption(label=text, value=val))
            else:
                # Radio or checkbox — siblings share the same name.
                for sibling_el in div.find_all(input_type):
                    val = sibling_el.get("value", "").strip()
                    sib_label = div.find("label", attrs={"for": sibling_el.get("id", "")})
                    text = sib_label.get_text(strip=True) if sib_label else val
                    if val:
                        options.append(QuestionOption(label=text, value=val))

        return FormQuestion(
            name=name,
            label=label.rstrip("*").strip(),
            field_type=field_type,
            required=required,
            options=options,
        )

    except Exception:
        logger.debug(
            "Could not parse Lever application-question div",
            exc_info=True,
            extra={"phase": "ats", "action": "parse_question_error"},
        )
        return None
