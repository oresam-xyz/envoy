"""
ATS adapter for the local mock job board — safe local testing.

Handles apply URLs on localhost:8889 / 127.0.0.1:8889.

get_form():  GET {apply_url}  — parses Greenhouse-format questions into FormSpec

On connection error: raises RuntimeError with a clear "start the server" message.

Run the mock server before using this adapter:
    uvicorn tools.mock_board.main:app --port 8889 --reload
"""

from __future__ import annotations

import logging

import httpx

from envoy.ats.base import ATSAdapter
from envoy.ats.schemas import (
    FormQuestion,
    FormSpec,
    QuestionOption,
)

logger = logging.getLogger("envoy.ats.mock_board")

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
