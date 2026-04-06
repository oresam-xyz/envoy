"""
Greenhouse ATS adapter.

Handles application forms hosted at boards.greenhouse.io using the public
Greenhouse Board API. No authentication required — pure httpx, no Playwright.

get_form():
    GET https://boards-api.greenhouse.io/v1/boards/{slug}/jobs/{id}?questions=true
    Returns a FormSpec with all custom screening questions.

submit():
    POST https://boards.greenhouse.io/{slug}/jobs/{id}
    Multipart form-data: custom answers + resume file + cover letter text.
"""

from __future__ import annotations

import logging
from pathlib import Path
from urllib.parse import urlparse

import httpx

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import (
    ApplicationResult,
    FilledForm,
    FormQuestion,
    FormSpec,
    QuestionOption,
)

logger = logging.getLogger("envoy.ats.greenhouse")

_API_BASE = "https://boards-api.greenhouse.io/v1/boards"
_SUBMIT_BASE = "https://boards.greenhouse.io"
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
        """Fetch the Greenhouse application form questions for a job.

        Calls the public questions API and returns a FormSpec. Resume and
        cover-letter fields are excluded — they are submitted directly in
        submit() without going through the resolver pipeline.
        """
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

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """Submit a completed Greenhouse application.

        Posts multipart form-data to the Greenhouse apply endpoint.
        Resume file is required — returns failure immediately if missing.
        Cover letter text is included if provided.
        """
        apply_url = job.get("apply_url", "")
        slug, job_id = _parse_apply_url(apply_url)
        submit_url = f"{_SUBMIT_BASE}/{slug}/jobs/{job_id}"

        logger.debug(
            "GreenhouseAdapter.submit: url=%r answers=%d",
            submit_url,
            len(filled_form.answers),
            extra={"phase": "ats", "action": "submit", "slug": slug, "job_id": job_id},
        )

        # Split answers into file fields and regular fields
        files: dict = {}
        data: dict = {}

        for answer in filled_form.answers:
            name = answer.name
            value = answer.value

            if name == "resume":
                # Value is a file path — open and attach as multipart file
                resume_path = Path(str(value))
                if not resume_path.exists():
                    logger.error(
                        "GreenhouseAdapter.submit: resume file not found: %r",
                        str(value),
                        extra={"phase": "ats", "action": "submit_no_resume"},
                    )
                    return ApplicationResult(
                        success=False,
                        adapter="greenhouse",
                        external_id=None,
                        notes=f"resume file not found: {value}",
                    )
                files["resume"] = (resume_path.name, resume_path.read_bytes(), _mime_type(resume_path))

            elif name == "resume_text":
                # Only post resume_text for plaintext files — PDFs produce garbled output
                path = Path(str(value))
                if path.suffix.lower() in {".txt", ".md"} and path.exists():
                    data["resume_text"] = path.read_text(errors="replace")

            elif name == "cover_letter_text":
                # Value is the cover letter text itself
                if value:
                    data["cover_letter_text"] = str(value)

            elif name == "cover_letter":
                # File upload — skip, we post cover_letter_text instead
                pass

            elif isinstance(value, list):
                data[name] = value  # type: ignore[assignment]

            else:
                data[name] = str(value)

        # Resume is required — fail fast if the resolver didn't provide it
        if "resume" not in files:
            logger.error(
                "GreenhouseAdapter.submit: no resume answer resolved — cannot submit",
                extra={"phase": "ats", "action": "submit_no_resume"},
            )
            return ApplicationResult(
                success=False,
                adapter="greenhouse",
                external_id=None,
                notes="resume field not resolved — check profile.resume_path",
            )

        try:
            response = httpx.post(submit_url, data=data, files=files, timeout=_TIMEOUT)
        except httpx.RequestError as exc:
            raise RuntimeError(f"Greenhouse submit request failed: {exc}") from exc

        if response.is_success:
            # Greenhouse returns a redirect or JSON on success
            external_id = _extract_external_id(response)
            logger.info(
                "GreenhouseAdapter.submit: accepted slug=%r job_id=%s external_id=%s",
                slug,
                job_id,
                external_id,
                extra={"phase": "ats", "action": "submitted", "slug": slug},
            )
            return ApplicationResult(
                success=True,
                adapter="greenhouse",
                external_id=external_id,
                notes=None,
            )

        if response.status_code == 422:
            logger.warning(
                "GreenhouseAdapter.submit: validation error slug=%r job_id=%s: %s",
                slug,
                job_id,
                response.text[:500],
                extra={"phase": "ats", "action": "submit_rejected", "slug": slug},
            )
            return ApplicationResult(
                success=False,
                adapter="greenhouse",
                external_id=None,
                notes=response.text[:500],
            )

        logger.error(
            "GreenhouseAdapter.submit: unexpected HTTP %d slug=%r job_id=%s",
            response.status_code,
            slug,
            job_id,
            extra={"phase": "ats", "action": "submit_error", "slug": slug},
        )
        return ApplicationResult(
            success=False,
            adapter="greenhouse",
            external_id=None,
            notes=f"HTTP {response.status_code}: {response.text[:200]}",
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

    Skips:
    - input_hidden fields (browser-populated lat/lng/location fields)
    - resume / cover_letter fields (handled separately in submit())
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


def _mime_type(path: Path) -> str:
    suffix = path.suffix.lower()
    return {
        ".pdf": "application/pdf",
        ".doc": "application/msword",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        ".txt": "text/plain",
    }.get(suffix, "application/octet-stream")


def _extract_external_id(response: httpx.Response) -> str | None:
    """Try to extract an application ID from a successful Greenhouse response."""
    try:
        body = response.json()
        return str(body.get("id") or body.get("application_id") or "")
    except Exception:
        return None
