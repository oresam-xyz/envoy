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
    """The full set of questions for a specific job application form.

    content_type controls which generator ApplicationRunner uses to produce the
    written content for this application:
      "cover_letter" — standard job application letter (default)
      "proposal"     — short freelance pitch (PPH, Freelancer, Twine, Truelancer)
      "none"         — no written content needed (one-click apply, email-only)

    # TODO: if a 4th distinct content type is needed, replace the CONTENT_GENERATORS
    # dict dispatch in ApplicationRunner with a TailoringAdapter class hierarchy
    # (one subclass per type, each owning both generate() and inject() logic).
    """

    job_id: int
    ats_type: str
    board_token: str | None
    questions: list[FormQuestion] = field(default_factory=list)
    content_type: str = "cover_letter"  # "cover_letter" | "proposal" | "none"


@dataclass
class FilledAnswer:
    """A resolved answer ready for submission."""

    name: str
    value: str | int | list  # type depends on field_type
    source: str = "unknown"      # profile | learned_exact | learned_semantic | llm | unknown
    confidence: float = 0.0


@dataclass
class ApplicationResult:
    """Result returned by ATSAdapter.submit()."""

    success: bool
    notes: str | None = None
    external_id: str | None = None  # adapter-assigned submission ID (e.g. Lever response ID)
    adapter: str | None = None      # adapter name (e.g. "email", "hire_resolve")
    redirect_domain: str | None = None  # set when CJ third-party redirects to an external ATS


@dataclass
class FilledForm:
    """A completed form ready to submit to an ATS."""

    form_spec: FormSpec
    answers: list[FilledAnswer]
    resume_path: str
    cover_letter: str | None
    app_id: int | None = None  # enables +app{id} From alias in EmailATSAdapter
    attachment_filename: str | None = None  # overrides tmp filename on CV attachment


