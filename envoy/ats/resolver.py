"""
AnswerResolver — Phase 4 core.

Resolves each FormQuestion through a 3-level priority chain:

  Level 1 — CandidateProfile direct mapping (confidence 1.0)
  Level 2 — LLM generation (confidence 0.7)
             (only when llm_client is provided, textarea + open-ended input_text)
  Level 3  — BLOCKED (required with no answer) or SKIPPED (optional with no answer)

Non-textarea fields not covered by Level 1 are blocked for manual completion.
The resolver works fully without an LLM client — Level 1 is always active.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from envoy.ats.schemas import FilledAnswer, FormQuestion, FormSpec

if TYPE_CHECKING:
    from envoy.candidate.profile import CandidateProfile
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.ats.resolver")

# ---------------------------------------------------------------------------
# Country name / code mapping for work-authorisation resolution
# ---------------------------------------------------------------------------

# Maps common label tokens → ISO 3166-1 alpha-2 codes stored in work_authorizations
_COUNTRY_TOKENS: dict[str, str] = {
    # Africa
    "south africa": "ZA", "za": "ZA",
    # UK / Europe
    "uk": "GB", "united kingdom": "GB", "great britain": "GB", "gb": "GB",
    "eu": "EU", "europe": "EU", "european union": "EU",
    "germany": "DE", "de": "DE",
    "france": "FR", "fr": "FR",
    "netherlands": "NL", "nl": "NL",
    "ireland": "IE", "ie": "IE",
    # North America
    "us": "US", "usa": "US", "united states": "US", "america": "US",
    "canada": "CA", "ca": "CA",
    # Other
    "australia": "AU", "au": "AU",
    "new zealand": "NZ", "nz": "NZ",
    "singapore": "SG", "sg": "SG",
    "india": "IN", "in": "IN",
    "remote": None,  # "authorized to work remotely" → no jurisdiction check
}

def _bool_to_yes_no(value: bool) -> str:
    return "Yes" if value else "No"


def _transform_language_check(raw_value: object, question: "FormQuestion") -> str | None:
    """Return 'Yes'/'No' based on whether the question's language is in profile.languages.

    raw_value is the CandidateProfile.languages list.
    Returns None if the language cannot be extracted from the question label
    (signals caller to fall through to next resolution level).
    """
    label = question.label.lower()
    # Strip common stems so we're left with the language name
    for stem in ("do you speak", "are you fluent in", "fluent in", "do you read", "language"):
        label = label.replace(stem, "")
    # Strip punctuation / filler
    label = re.sub(r"[?:,]", "", label).strip()
    if not label:
        return None
    languages: list[str] = raw_value or []  # type: ignore[assignment]
    match = any(label in lang.lower() or lang.lower() in label for lang in languages)
    return "Yes" if match else "No"


# Level 1 label-to-profile-field mapping.
# Entries are (label_substring, profile_attr, transform_fn_or_None).
# Checked in order — first match wins.
# transform_fn receives (raw_value, question) and returns str/int/list.
_L1_MAPPINGS: list[tuple[str, str, object]] = [
    ("preferred name",   "preferred_name",   None),
    ("first name",      "first_name",       None),
    ("last name",       "last_name",        None),
    ("surname",         "last_name",        None),
    ("family name",     "last_name",        None),
    ("email",           "email",            None),
    ("phone",           "phone",            None),
    ("mobile",          "phone",            None),
    ("linkedin",        "linkedin_url",     None),
    ("github",          "github_url",       None),
    ("portfolio",       "portfolio_url",    None),
    ("website",         "portfolio_url",    None),
    ("city",            "city",             None),
    ("salary",          "salary_floor",     None),
    ("notice period",   "notice_period",    None),
    ("gender",          "gender_identity",  None),
    ("veteran",         "veteran_status",   None),
    ("disability",      "disability_status", None),
    ("current company", "current_company",  None),
    ("most recent",     "current_company",  None),
    ("current employer","current_company",  None),
    ("job title",       "current_title",    None),
    ("current title",   "current_title",    None),
    ("school",          "school",           None),
    ("university",      "school",           None),
    ("college",         "school",           None),
    ("degree",          "degree",           None),
    ("national id",    "national_id",      None),
    ("sa id",          "national_id",      None),
    ("id number",      "national_id",      None),
    # Language fluency — "Do you speak X?" / "Are you fluent in X?"
    ("speak",           "languages",        _transform_language_check),
    ("fluent in",       "languages",        _transform_language_check),
    ("language",        "languages",        _transform_language_check),
]


_CURRENCY_SYMBOLS = {"ZAR": "R", "USD": "$", "GBP": "£", "EUR": "€", "AUD": "A$", "CAD": "C$"}


def _salary_format(raw, question) -> str:
    """Format salary_floor with currency symbol for form display.

    Reads salary_currency from the profile to produce e.g. 'R600 000'.
    Falls back to the raw integer as string if no currency is known.
    """
    try:
        amount = int(raw)
        # Access profile via closure isn't possible here — format as plain number.
        # The transform receives (raw_value, question), not the profile.
        # Currency symbol is prepended in _level1_profile below.
        return f"{amount:,}".replace(",", " ")
    except Exception:
        return str(raw)


def _extract_country_code(label: str) -> str | None:
    """Extract the most specific country token from a question label.

    Tries multi-word tokens first (longer match wins).
    Returns ISO code, or None if no country token found, or the string
    sentinel "REMOTE" if the question is about remote work authorisation.
    """
    label_lower = label.lower()
    # Sort by token length descending so "south africa" matches before "africa"
    for token in sorted(_COUNTRY_TOKENS, key=len, reverse=True):
        if token in label_lower:
            return _COUNTRY_TOKENS[token]  # may be None for "remote"
    return None


# ---------------------------------------------------------------------------
# Resolution result
# ---------------------------------------------------------------------------

@dataclass
class Resolution:
    answer: str | int | list | None
    confidence: float
    source: str  # profile | llm | blocked | skipped
    reason: str = ""


# ---------------------------------------------------------------------------
# AnswerResolver
# ---------------------------------------------------------------------------

class AnswerResolver:
    """Resolves a FormSpec into filled answers and a list of blocked questions."""

    def __init__(
        self,
        db: "DatabaseTracker",
        candidate: "CandidateProfile",
        llm_client=None,
    ) -> None:
        self._db = db
        self._candidate = candidate
        self._llm = llm_client
        # Cache portfolio items for LLM context — loaded once per resolver instance
        self._portfolio: list[dict] = [dict(r) for r in self._db.get_portfolio_items()]

    # ------------------------------------------------------------------
    # Fingerprint
    # ------------------------------------------------------------------

    @staticmethod
    def _question_fingerprint(label: str) -> str:
        import hashlib
        return hashlib.sha256(label.lower().strip().encode()).hexdigest()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def resolve_form(
        self,
        form_spec: FormSpec,
        job: dict | None = None,
        app_id: int | None = None,
    ) -> tuple[list[FilledAnswer], list[tuple[FormQuestion, str]], list[FormQuestion]]:
        """Resolve all questions in form_spec.

        Returns:
            (filled_answers, blocked_questions, disqualifying_questions)
            blocked_questions are (FormQuestion, reason) pairs for required fields
            that could not be resolved, where reason explains why resolution failed.
            disqualifying_questions are fields whose answers indicate the job is
            incompatible with the candidate's preferences (e.g. office required
            when candidate is remote-only). Caller should abort and disqualify
            the job rather than proceeding to submission.
        """
        job = job or {}
        self._app_id = app_id  # used by _level1_profile to tag the email field
        filled: list[FilledAnswer] = []
        blocked: list[tuple[FormQuestion, str]] = []
        disqualifiers: list[FormQuestion] = []

        # When using a remote (paid) LLM, stop processing as soon as a required
        # question can't be resolved — the application will go to needs_input
        # regardless, and any Level 2 textarea calls after the first blocked field
        # are wasted tokens. Ollama (local, free) processes the full form always.
        _llm_is_remote = bool(self._llm) and not getattr(self._llm, "is_local", True)

        for question in form_spec.questions:
            resolution = self._resolve_one(question, job)
            if resolution.source == "disqualify":
                disqualifiers.append(question)
                break  # no point processing further
            elif resolution.source == "blocked":
                blocked.append((question, resolution.reason))
                if _llm_is_remote:
                    break
            elif resolution.source == "skipped":
                pass  # optional field with no answer — omit from submission
            else:
                filled.append(FilledAnswer(
                    name=question.name,
                    value=resolution.answer,
                    source=resolution.source,
                    confidence=resolution.confidence,
                ))
                logger.debug(
                    "Resolved %r via %s (conf=%.2f)",
                    question.label, resolution.source, resolution.confidence,
                )

        return filled, blocked, disqualifiers

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _resolve_one(self, question: FormQuestion, job: dict) -> Resolution:
        """Run the priority chain for a single question.

        Priority:
          1. Direct profile mapping (deterministic)
          2. Learned answers — exact fingerprint match from DB
          3. LLM generation (textarea + open-ended input_text)
          4. Blocked / skipped
        """
        # Level 1: direct profile mapping
        r = self._level1_profile(question, job)
        if r is not None:
            return r

        # Level 2: learned answers (exact fingerprint match)
        fp = self._question_fingerprint(question.label)
        row = self._db.get_learned_answer(fp)
        if row:
            return Resolution(answer=row["answer_value"], confidence=0.9, source="learned_exact")

        # Level 3: LLM generation — textarea and open-ended input_text fields
        if self._llm is not None and question.field_type in ("textarea", "input_text") and not question.options:
            r = self._level2_llm(question, job)
            if r is not None:
                return r

        # Level 4: blocked or skipped
        reason = self._blocking_reason(question)
        if question.required:
            return Resolution(answer=None, confidence=0.0, source="blocked", reason=reason)
        return Resolution(answer=None, confidence=0.0, source="skipped", reason=reason)

    # ------------------------------------------------------------------
    # Level 1 — profile mapping
    # ------------------------------------------------------------------

    def _level1_profile(self, question: FormQuestion, job: dict) -> Resolution | None:
        label_lower = question.label.lower()

        # bid_amount fields on freelance platforms (Upwork, Truelancer) — pre-fill
        # from the posted project budget so the LLM doesn't invent a figure.
        # Hourly listings are excluded: salary_min/max is an hourly rate, not a
        # project total, and bidding the hourly rate as a fixed amount is wrong.
        # TODO: when Upwork/Truelancer auto-submit is implemented, move bid_amount
        # out of form questions entirely and compute in submit() from board_token
        # (recommended_bid → budget midpoint) as Freelancer and PPH now do.
        if "bid amount" in label_lower:
            if job.get("salary_period") == "hourly":
                return None  # don't use hourly rate as a fixed-price bid
            budget = job.get("salary_max") or job.get("salary_min")
            if budget:
                return Resolution(answer=str(int(budget)), confidence=0.8, source="profile")
            return None  # optional field — falls through to skipped

        # Special case: privacy/consent acknowledgement selects
        # e.g. "By selecting 'I agree' ... privacy policy" — always accept
        if any(kw in label_lower for kw in ("privacy policy", "i agree", "i understand", "candidate privacy", "data privacy", "gdpr")):
            if question.options:
                # Pick the first option that contains "agree" or "accept"; fall back to first option
                for opt in question.options:
                    if any(w in opt.label.lower() for w in ("agree", "accept", "yes", "consent")):
                        return Resolution(answer=opt.label, confidence=1.0, source="profile")
                return Resolution(answer=question.options[0].label, confidence=1.0, source="profile")
            return Resolution(answer="I Agree", confidence=1.0, source="profile")

        # Special case: referral source ("how did you hear about us?")
        # Priority: settings override → board name → "Job Application Agent"
        if any(kw in label_lower for kw in ("hear about", "referral", "how did you")):
            flat = self._db.get_settings()
            override = flat.get("application.referral_source", "")
            if override:
                return Resolution(answer=override, confidence=1.0, source="profile")
            source = job.get("source") or job.get("board") or ""
            if source:
                formatted = source.replace("_", " ").title()
                return Resolution(answer=formatted, confidence=1.0, source="profile")
            return Resolution(answer="Job Application Agent", confidence=1.0, source="profile")

        # Special case: "have you previously worked here?" — always No unless
        # the profile explicitly records prior employment at this company.
        # Workday encodes this as formField-candidateIsPreviousWorker.
        if any(kw in label_lower for kw in (
            "previously worked", "previous worker", "worked here before",
            "former employee", "previously employed",
        )):
            return Resolution(answer="No", confidence=1.0, source="profile")

        # Special case: EEO / diversity fields — use profile value if set, else decline.
        # Workday surfaces these in Step 4 (Self Identify). The profile fields
        # gender_identity, veteran_status, disability_status are checked by the
        # general _L1_MAPPINGS above, but if they are unset we return a safe
        # "Decline to state" rather than blocking the application.
        if any(kw in label_lower for kw in ("race", "ethnicity", "self identify", "self-identify")):
            _eth = getattr(self._candidate, "ethnicity", None) or []
            if _eth:
                return Resolution(answer=str(_eth[0]), confidence=1.0, source="profile")
            return Resolution(answer="Prefer not to say", confidence=1.0, source="profile")

        # Special case: work authorisation (jurisdiction-aware)
        if any(kw in label_lower for kw in ("work authorization", "work authorisation",
                                             "authorized to work", "authorised to work",
                                             "right to work", "eligible to work",
                                             "legally authorized", "legally authorised")):
            return self._resolve_work_auth(question)

        # Special case: nationality — default to first option (South Africa = "1")
        if "nationality" in label_lower:
            if question.options:
                return Resolution(answer=question.options[0].value, confidence=1.0, source="profile")
            return Resolution(answer="South African", confidence=1.0, source="profile")

        # Special case: work eligibility — default to citizen/PR ("1") unless
        # requires_sponsorship is set on the profile
        if "work eligibility" in label_lower or "eligibility to work" in label_lower:
            if getattr(self._candidate, "requires_sponsorship", False):
                val = "3"  # requires sponsorship
            else:
                val = "1"  # citizen or permanent residence
            return Resolution(answer=val, confidence=1.0, source="profile")

        # Special case: resume fields — differentiate by field_type.
        # Both "resume" (input_file) and "resume_text" (textarea) share the label
        # "Resume/CV", so we handle them here before the general L1 loop.
        if "resume" in label_lower or question.name in ("resume", "resume_text", "cvUpload"):
            if question.field_type == "input_file":
                path = self._candidate.resume_path
                if path:
                    return Resolution(answer=path, confidence=1.0, source="profile")
                if question.required:
                    return Resolution(answer=None, confidence=0.0, source="blocked")
                return Resolution(answer=None, confidence=0.0, source="skipped")
            elif question.field_type == "textarea":
                text = self._candidate.resume_text
                if text:
                    return Resolution(answer=text, confidence=1.0, source="profile")
                return Resolution(answer=None, confidence=0.0, source="skipped")

        # Special case: cover letter — always skipped at L1; text comes from LLM / FilledForm
        if "cover letter" in label_lower:
            return Resolution(answer=None, confidence=0.0, source="skipped")

        # Special case: current company / employer — respect unemployed status.
        # "previous employer" catches labels like "current or previous employer".
        if any(kw in label_lower for kw in ("current company", "current employer", "previous employer")):
            if not self._candidate.currently_employed:
                if question.required:
                    return Resolution(answer="N/A", confidence=1.0, source="profile")
                return Resolution(answer=None, confidence=0.0, source="skipped")
            # Employed — fall through to general mapping

        # Special case: remote work intent ("do you plan to work remotely?")
        if "work remotely" in label_lower or "plan to work remote" in label_lower:
            val = _bool_to_yes_no(self._candidate.remote_ok)
            return Resolution(answer=val, confidence=1.0, source="profile")

        # Special case: office attendance / commute willingness
        # e.g. "are you willing to work from the office regularly?" / "commutable distance"
        if any(kw in label_lower for kw in (
            "commutable distance", "work from the office", "willing to work from office",
            "come into the office", "office regularly", "in the office",
        )):
            if self._candidate.remote_ok:
                # Candidate prefers remote — this job requires office attendance.
                # Signal disqualification rather than answering.
                return Resolution(answer=None, confidence=0.0, source="disqualify")
            return Resolution(answer="Yes", confidence=1.0, source="profile")

        # Special case: sponsorship
        if "sponsor" in label_lower:
            val = _bool_to_yes_no(self._candidate.requires_sponsorship)
            return Resolution(answer=val, confidence=1.0, source="profile")

        # Special case: full name (single-field name — used by Lever and similar ATS)
        if "full name" in label_lower:
            first = self._candidate.first_name or ""
            last = self._candidate.last_name or ""
            full = f"{first} {last}".strip()
            if full:
                return Resolution(answer=full, confidence=1.0, source="profile")

        # Special case: email — tag with hashed alias for inbox linking (Phase 5a)
        if "email" in label_lower and self._candidate.email:
            app_id = getattr(self, "_app_id", None)
            if app_id is not None:
                from envoy.email.monitor import _app_alias_tag
                user, _, domain = self._candidate.email.partition("@")
                tagged = f"{user}+{_app_alias_tag(app_id)}@{domain}"
                return Resolution(answer=tagged, confidence=1.0, source="profile")

        # General mappings
        for substring, attr, transform in _L1_MAPPINGS:
            if substring in label_lower:
                raw = getattr(self._candidate, attr, None)
                if raw is None:
                    return None  # field not set → fall through to next levels
                value = transform(raw, question) if transform else raw
                if isinstance(value, bool):
                    value = _bool_to_yes_no(value)
                elif not isinstance(value, (str, int, float, list)):
                    value = str(value)
                # Format salary with currency symbol
                if attr == "salary_floor" and isinstance(value, int):
                    currency = getattr(self._candidate, "salary_currency", None) or ""
                    symbol = _CURRENCY_SYMBOLS.get(currency, currency)
                    value = f"{symbol}{value:,}".replace(",", " ")
                return Resolution(answer=value, confidence=1.0, source="profile")

        return None

    def _blocking_reason(self, question: FormQuestion) -> str:
        """Explain why a question could not be resolved — shown in the dashboard."""
        label_lower = question.label.lower()
        # Check if an L1 mapping exists for this label but the profile field is unset
        for substring, attr, _ in _L1_MAPPINGS:
            if substring in label_lower:
                return f"Profile field '{attr}' is not set — update your profile"
        # Dropdown with no profile mapping
        if question.options:
            return "Dropdown with no profile mapping — choose an option manually"
        # LLM was available but generated nothing (open-text field)
        if self._llm is not None:
            return "LLM could not generate an answer — add more context to your profile"
        # No LLM at all
        return "No profile mapping and no LLM available — add this to your answer bank or profile"

    def _resolve_work_auth(self, question: FormQuestion) -> Resolution:
        """Resolve a work-authorisation question with jurisdiction awareness."""
        code = _extract_country_code(question.label)

        if code is None:
            # No country found in label — cannot determine jurisdiction safely → block
            if question.required:
                logger.debug("Work auth question with no extractable country: %r", question.label)
                return Resolution(answer=None, confidence=0.0, source="blocked",
                                  reason="Work authorisation question — could not determine jurisdiction from label; answer manually")
            return Resolution(answer=None, confidence=0.0, source="skipped")

        # Check if candidate is authorised for this jurisdiction
        authorised = code in self._candidate.work_authorizations
        val = _bool_to_yes_no(authorised)
        return Resolution(answer=val, confidence=1.0, source="profile")

    # ------------------------------------------------------------------
    # Level 2 — LLM textarea generation
    # ------------------------------------------------------------------

    def _level2_llm(self, question: FormQuestion, job: dict) -> Resolution | None:
        from envoy.llm.answer import generate_answer
        try:
            text = generate_answer(
                question, job, self._candidate, self._llm,
                portfolio_items=self._portfolio,
            )
            if text:
                return Resolution(answer=text, confidence=0.7, source="llm")
        except Exception:
            logger.debug("LLM answer generation failed for %r", question.label, exc_info=True)
        return None
