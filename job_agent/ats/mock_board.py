"""
ATS adapter for the local mock job board — safe local testing.

Handles apply URLs on localhost:8889 / 127.0.0.1:8889.

get_form():  GET {apply_url}  — parses Greenhouse-format questions into FormSpec
submit():    POST {apply_url} — multipart form-data, returns fake external_id

On connection error: raises RuntimeError with a clear "start the server" message.

Run the mock server before using this adapter:
    uvicorn tools.mock_board.main:app --port 8889 --reload
"""

from __future__ import annotations

import logging
from pathlib import Path

import httpx

from job_agent.ats.base import ATSAdapter
from job_agent.ats.schemas import (
    ApplicationResult,
    FilledForm,
    FormQuestion,
    FormSpec,
    QuestionOption,
)

logger = logging.getLogger("job_agent.ats.mock_board")

_SERVER_NOT_RUNNING = (
    "Mock board server is not running — start with: "
    "uvicorn tools.mock_board.main:app --port 8889"
)


class MockBoardATSAdapter(ATSAdapter):
    """ATS adapter for the local mock job board (tools/mock_board/)."""

    def detect(self, apply_url: str) -> bool:
        return "localhost:8889" in apply_url or "127.0.0.1:8889" in apply_url

    def get_form(self, job: dict) -> FormSpec:
        """GET {apply_url} and parse Greenhouse-format questions into FormSpec."""
        apply_url = job.get("apply_url", "")
        logger.debug(
            "MockBoardATSAdapter.get_form: url=%r",
            apply_url,
            extra={"phase": "ats", "action": "get_form"},
        )

        try:
            response = httpx.get(apply_url, timeout=10.0)
            response.raise_for_status()
        except httpx.ConnectError:
            raise RuntimeError(_SERVER_NOT_RUNNING) from None
        except httpx.RequestError as exc:
            raise RuntimeError(f"Mock board request failed: {exc}") from exc

        data = response.json()
        questions = _parse_questions(data.get("questions", []))

        job_id = job.get("id") or data.get("id")
        return FormSpec(
            job_id=int(job_id),
            ats_type="mock_board",
            board_token="mock",
            questions=questions,
        )

    def submit(self, job: dict, filled_form: FilledForm) -> ApplicationResult:
        """POST {apply_url} as multipart/form-data and return ApplicationResult."""
        apply_url = job.get("apply_url", "")
        logger.debug(
            "MockBoardATSAdapter.submit: url=%r answers=%d",
            apply_url,
            len(filled_form.answers),
            extra={"phase": "ats", "action": "submit"},
        )

        # Build multipart payload
        fields: dict[str, str] = {
            answer.name: str(answer.value)
            for answer in filled_form.answers
        }
        files = None

        if filled_form.resume_path:
            resume_path = Path(filled_form.resume_path)
            if resume_path.exists():
                files = {
                    "resume": (resume_path.name, resume_path.read_bytes(), "application/pdf")
                }

        try:
            if files:
                response = httpx.post(apply_url, data=fields, files=files, timeout=15.0)
            else:
                response = httpx.post(apply_url, data=fields, timeout=15.0)
        except httpx.ConnectError:
            raise RuntimeError(_SERVER_NOT_RUNNING) from None
        except httpx.RequestError as exc:
            raise RuntimeError(f"Mock board submit failed: {exc}") from exc

        if response.status_code == 200:
            body = response.json()
            logger.info(
                "Mock board submission accepted: external_id=%s",
                body.get("id"),
                extra={"phase": "ats", "action": "submitted"},
            )
            return ApplicationResult(
                success=True,
                adapter="mock_board",
                external_id=body.get("id"),
                notes=None,
            )

        if response.status_code == 422:
            body = response.json()
            errors = body.get("errors", [])
            logger.warning(
                "Mock board rejected submission: %s",
                errors,
                extra={"phase": "ats", "action": "submit_rejected"},
            )
            return ApplicationResult(
                success=False,
                adapter="mock_board",
                external_id=None,
                notes=str(errors),
            )

        response.raise_for_status()
        # unreachable — raise_for_status covers everything else
        return ApplicationResult(
            success=False,
            adapter="mock_board",
            external_id=None,
            notes=f"Unexpected HTTP {response.status_code}",
        )


# ── Internal helpers ──────────────────────────────────────────────────────────


def _parse_questions(raw_questions: list[dict]) -> list[FormQuestion]:
    """Map Greenhouse-format question dicts to list[FormQuestion]."""
    questions: list[FormQuestion] = []
    for q in raw_questions:
        label = q.get("label", "")
        required = bool(q.get("required", False))
        for f in q.get("fields", []):
            options = [
                QuestionOption(label=v.get("label", ""), value=v.get("value", ""))
                for v in f.get("values", [])
            ]
            questions.append(
                FormQuestion(
                    name=f.get("name", ""),
                    label=label,
                    field_type=f.get("type", "input_text"),
                    required=required,
                    options=options,
                )
            )
    return questions
