"""
Greenhouse ATS adapter.

Fetches application form questions from boards.greenhouse.io using the public
Greenhouse Board API. No authentication required — pure httpx, no Playwright.

get_form():
    GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{id}?questions=true
    Returns a FormSpec with all custom screening questions.
"""

from __future__ import annotations

import logging
from urllib.parse import urlparse

import httpx

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import (
    FormQuestion,
    FormSpec,
    QuestionOption,
)

logger = logging.getLogger("envoy.ats.greenhouse")

_API_BASE = "https://boards-api.greenhouse.io/v1/boards"
_TIMEOUT = 20.0

# File field names — included in FormSpec, resolved via L1 profile mappings,
# submitted as file uploads (resume) or plain text (cover_letter_text).
_FILE_FIELDS = {"resume", "resume_text", "cover_letter", "cover_letter_text"}

# Greenhouse API field types → FormQuestion field_type
_TYPE_MAP: dict[str, str] = {
    "input_text": "input_text",
    "textarea": "textarea",
    "input_file": "input_file",
    "multi_value_single_select": "multi_value_single_select",
    "multi_value_multi_select": "multi_value_multi_select",
}


class GreenhouseAdapter(ATSAdapter):
    """ATS adapter for Greenhouse job boards (boards.greenhouse.io)."""

    def detect(self, apply_url: str) -> bool:
        return "boards.greenhouse.io" in apply_url

    def get_form(self, job: dict) -> FormSpec:
        """Fetch the Greenhouse application form questions for a job."""
        apply_url = job.get("apply_url", "")
        slug, job_id = _parse_apply_url(apply_url)

        url = f"{_API_BASE}/{slug}/jobs/{job_id}?questions=true"
        logger.debug(
            "GreenhouseAdapter.get_form: url=%r",
            url,
            extra={"phase": "ats", "action": "get_form", "slug": slug, "job_id": job_id},
        )

        try:
            response = httpx.get(url, timeout=_TIMEOUT)
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise RuntimeError(
                f"Greenhouse questions API returned HTTP {exc.response.status_code} for {url}"
            ) from exc
        except httpx.RequestError as exc:
            raise RuntimeError(f"Greenhouse questions API request failed: {exc}") from exc

        data = response.json()
        questions = _parse_questions(data.get("questions", []))

        logger.info(
            "GreenhouseAdapter.get_form: slug=%r job_id=%s questions=%d",
            slug,
            job_id,
            len(questions),
            extra={"phase": "ats", "action": "get_form_complete", "slug": slug},
        )
        return FormSpec(
            job_id=int(job_id),
            ats_type="greenhouse",
            board_token=slug,
            questions=questions,
        )



# ── Internal helpers ──────────────────────────────────────────────────────────


def _parse_apply_url(apply_url: str) -> tuple[str, str]:
    """Extract (slug, job_id) from a boards.greenhouse.io apply URL.

    Expected format: https://boards.greenhouse.io/{slug}/jobs/{job_id}
    """
    try:
        parsed = urlparse(apply_url)
        segments = [s for s in parsed.path.split("/") if s]
        # segments: [slug, "jobs", job_id]
        if len(segments) >= 3 and segments[1] == "jobs":
            return segments[0], segments[2]
    except Exception:
        pass
    raise ValueError(f"Cannot parse Greenhouse apply URL: {apply_url!r}")


def _parse_questions(raw_questions: list[dict]) -> list[FormQuestion]:
    """Map Greenhouse API question dicts to list[FormQuestion].

    Skips input_hidden fields (browser-populated lat/lng/location fields).
    """
    questions: list[FormQuestion] = []
    for q in raw_questions:
        label = q.get("label", "")
        required = bool(q.get("required", False))
        for f in q.get("fields", []):
            name = f.get("name", "")
            raw_type = f.get("type", "input_text")

            # Skip hidden fields — browser-only, not submittable programmatically
            if raw_type == "input_hidden":
                continue

            # File fields are included — resolved via L1 mappings in the resolver
            # (resume → profile.resume_path, cover_letter → profile cover letter)
            # submit() detects input_file answers and opens them for multipart upload

            field_type = _TYPE_MAP.get(raw_type, "input_text")
            options = [
                QuestionOption(label=v.get("label", ""), value=str(v.get("value", "")))
                for v in f.get("values", [])
            ]
            questions.append(
                FormQuestion(
                    name=name,
                    label=label,
                    field_type=field_type,
                    required=required,
                    options=options,
                )
            )
    return questions


