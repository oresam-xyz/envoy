"""ATS form schemas for Phase 4 — pure dataclasses, no network/DB dependencies."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class QuestionOption:
    """A selectable option for a single- or multi-select form field."""

    label: str
    value: str | int


@dataclass
class FormQuestion:
    """A single question/field returned by an ATS get_form() call."""

    name: str       # field name used in the submission payload
    label: str      # human-readable label (used for fingerprinting and display)
    field_type: str  # input_text | textarea | input_file | multi_value_single_select | multi_value_multi_select
    required: bool
    options: list[QuestionOption] = field(default_factory=list)  # empty for free-text fields


@dataclass
class FormSpec:
    """The full set of questions for a specific job application form."""

    job_id: int
    ats_type: str
    board_token: str | None
    questions: list[FormQuestion] = field(default_factory=list)


@dataclass
class FilledAnswer:
    """A resolved answer ready for submission."""

    name: str
    value: str | int | list  # type depends on field_type
    source: str = "unknown"      # profile | learned_exact | learned_semantic | llm | unknown
    confidence: float = 0.0


@dataclass
class FilledForm:
    """A completed form ready to submit to an ATS."""

    form_spec: FormSpec
    answers: list[FilledAnswer]
    resume_path: str
    cover_letter: str | None
    app_id: int | None = None  # enables +app{id} From alias in EmailATSAdapter
    attachment_filename: str | None = None  # overrides tmp filename on CV attachment


@dataclass
class ApplicationResult:
    """Result returned by an ATS adapter after a submit() call."""

    success: bool
    adapter: str
    external_id: str | None
    notes: str | None
