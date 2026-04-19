"""
LLM-powered answer functions for Phase 4c.

Three responsibilities:
  1. generate_answer()    — Level 3 resolver: generate textarea answers from scratch
  2. normalize_answer()   — rewrite raw user input as professional English
  3. is_same_question()   — semantic question matching for the answer bank

All functions accept an explicit LLMClient — no global state.
No LLM dependency outside envoy/llm/.
"""

from __future__ import annotations

import logging
import re
import textwrap
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.ats.schemas import FormQuestion
    from envoy.candidate.profile import CandidateProfile
    from envoy.llm.client import LLMClient

from envoy.llm.client import truncate_to_tokens

logger = logging.getLogger("envoy.llm.answer")

# Banned words and surgical replacements — kept in sync with cover_letter.py.
# Applied as a deterministic post-processing pass on every generated answer.
_BANNED_ANSWER = [
    "passionate", "passion",
    "excited", "excites", "excitement", "exciting",
    "thrilled", "eager", "eagerly", "eagerness",
    "enthusiastic", "enthusiasm",
    "delighted", "honoured", "honored",
    "dynamic", "synergy", "leverage", "leveraging", "leveraged",
    "spearheaded", "team player", "fast learner",
]
_SURGICAL_ANSWER: list[tuple[str, str]] = [
    # Verb forms before bare-word replacements so longer patterns win
    (r'\bexcites?\s+me\s+(?:about|to)\b',                'draws me to'),
    (r'\b(excited|excites?|eager|enthusiastic)\s+(?:about|to)\b', 'looking forward to'),
    (r'\b(excited|excites?|eager|enthusiastic)\s+by\b',  'drawn to'),
    (r'\bexcited\b',          'ready'),
    (r'\bexcites?\b',         'motivates'),
    (r'\bexcitement\b',       'anticipation'),
    (r'\bexciting\b',         'compelling'),
    (r'\beagerly\b',          'readily'),
    (r'\beagerness\b',        'readiness'),
    (r'\benthusiastically\b', 'keenly'),
    (r'\benthusiasm\b',       'interest'),
    (r'\bthrilled\b',         'pleased'),
    (r'\bpassionate\b',       'committed'),
    (r'\bpassion\b',          'commitment'),
    (r'\bdelighted\b',        'glad'),
    (r'\bhonoured\b',         'glad'),
    (r'\bhonored\b',          'glad'),
    (r'\bdynamic\b',          'strong'),
    (r'\bsynergy\b',          'alignment'),
    (r'\bleveraging\b',       'applying'),
    (r'\bleveraged\b',        'applied'),
    (r'\bleverage\b',         'apply'),
    (r'\bspearheaded\b',      'led'),
]


def _strip_banned_words(text: str) -> str:
    """Apply surgical banned-word replacements to an answer string."""
    violations = [w for w in _BANNED_ANSWER if re.search(r'\b' + re.escape(w) + r'\b', text, re.IGNORECASE)]
    if violations:
        logger.debug("Banned words in generated answer — applying surgical fixes: %s", violations)
        for pattern, replacement in _SURGICAL_ANSWER:
            text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)
    return text


def _build_portfolio_section(portfolio_items: list[dict]) -> str:
    """Format portfolio items as a bullet list for prompt inclusion.

    Favourites (favorite=1) are sorted first and given a ★ prefix with a
    longer description cap (400 chars) so the LLM can draw on richer context
    when answering questions about work the candidate is proud of.
    Non-favourites cap at 120 chars.
    """
    if not portfolio_items:
        return ""

    favourites = [i for i in portfolio_items if i.get("favorite")]
    others     = [i for i in portfolio_items if not i.get("favorite")]
    ordered    = favourites + others

    lines = []
    if favourites:
        lines.append("(★ = candidate's favourite projects — all are personal/independent work)")
    for item in ordered:
        is_fav = bool(item.get("favorite"))
        prefix = "★ " if is_fav else "- "
        title  = item.get("title") or ""
        desc   = (item.get("description") or "").strip()
        cap    = 400 if is_fav else 200
        tech   = item.get("tech_stack") or []
        if isinstance(tech, str):
            import json as _json
            try:
                tech = _json.loads(tech)
            except Exception:
                tech = []
        line = f"{prefix}[personal project] {title}"
        if desc:
            line += f": {desc[:cap].rstrip()}"
        if tech:
            line += f" [{', '.join(tech)}]"
        lines.append(line)
    return "\nPORTFOLIO PROJECTS (all personal/independent — NOT done at any employer):\n" + "\n".join(lines) + "\n"


def generate_answer(
    question: "FormQuestion",
    job: dict,
    profile: "CandidateProfile",
    llm: "LLMClient",
    portfolio_items: list[dict] | None = None,
) -> str:
    """Generate a professional answer for an open-ended form question.

    Grounds the answer in the candidate's profile, resume, portfolio, and job context.
    Instructs the model to avoid generic filler and be specific and concise.
    """
    company = job.get("company") or "the company"
    title = job.get("title") or "this role"
    description_excerpt = truncate_to_tokens(job.get("description") or "")[:800]

    # Only include profile fields that are actually set — omitting a field
    # is safer than passing "not specified", which can prompt hallucination.
    profile_lines = [f"Candidate: {profile.first_name} {profile.last_name}"]
    if profile.years_of_experience:
        profile_lines.append(f"Years of experience: {profile.years_of_experience}")
    if profile.current_company:
        profile_lines.append(f"Current company: {profile.current_company}")
    if profile.linkedin_url:
        profile_lines.append(f"LinkedIn: {profile.linkedin_url}")
    if profile.github_url:
        profile_lines.append(f"GitHub: {profile.github_url}")
    profile_summary = "\n".join(profile_lines)

    resume_section = ""
    if profile.resume_text:
        # Trim to ~2000 chars — enough for experience + projects without blowing context
        resume_section = f"\nRESUME:\n{profile.resume_text[:2000]}\n"

    portfolio_section = _build_portfolio_section(portfolio_items or [])

    prompt = textwrap.dedent(f"""
        You are helping a job applicant fill out a job application form.

        STRICT RULES — follow these before anything else:
        1. Use ONLY the facts provided below — do not invent names, titles, dates, or details.
        2. "{company}" is the company being APPLIED TO — the candidate does NOT work there.
           Never write "At {company}, I..." or attribute any work to {company}.
           Only reference employers that appear in the RESUME section below.
        3. Portfolio projects are PERSONAL/INDEPENDENT work, NOT done at any employer.
           When referencing a portfolio project, you MUST frame it as personal work:
           "In my own time, I built...", "As a personal project, I...", "Outside of work, I..."
           NEVER say "At [company] I built X" for a portfolio project.
        4. Only attribute work to an employer if the RESUME explicitly states it.
           If an employer's experience bullets are missing or sparse, do NOT invent work —
           speak in general terms or draw on personal portfolio projects instead.
        5. If a fact is unavailable, speak in general terms rather than inventing specifics.

        JOB DETAILS:
        Company: {company}
        Role: {title}
        Description excerpt: {description_excerpt}

        CANDIDATE PROFILE:
        {profile_summary}{resume_section}{portfolio_section}
        QUESTION:
        {question.label}

        Write a professional, specific, and concise answer (2-4 sentences for most questions,
        longer if the question requires it).
        Avoid generic phrases like "I am passionate about" or "I am a team player".
        Return only the answer text, nothing else.
    """).strip()

    return _strip_banned_words(llm.complete(prompt))


def normalize_answer(
    raw: str,
    question: "FormQuestion",
    llm: "LLMClient",
) -> str:
    """Rewrite a raw user-typed answer as professional, well-structured English.

    Preserves all factual content — only improves grammar, tone, and formatting.
    """
    prompt = textwrap.dedent(f"""
        The following is a raw answer a job applicant typed for a job application question.
        Rewrite it as professional, well-structured English suitable for a job application.
        Preserve ALL factual content. Only improve grammar, tone, and formatting.
        Do not add new claims or remove any information the applicant stated.

        QUESTION: {question.label}
        RAW ANSWER: {raw}

        Return only the rewritten answer text, nothing else.
    """).strip()

    return llm.complete(prompt)


def is_same_question(
    new_question: "FormQuestion",
    candidate_question: "FormQuestion",
    profile: "CandidateProfile",
    llm: "LLMClient",
) -> bool:
    """Return True if this candidate would give the same answer to both questions.

    Considers jurisdiction, company name, technology, and any other context that
    would make the answers differ. Uses structured output for reliable extraction.
    """
    schema = {"same_answer": "boolean"}

    prompt = textwrap.dedent(f"""
        A job applicant is filling out job application forms.

        CANDIDATE: {profile.first_name} {profile.last_name}, email: {profile.email}
        Work authorizations: {profile.work_authorizations}

        QUESTION A: {new_question.label}
        QUESTION B: {candidate_question.label}

        Would this specific candidate give the SAME answer to both questions?
        Consider:
        - Jurisdiction differences (e.g. "authorized in US" vs "authorized in UK" → different)
        - Company-specific context (e.g. "Why Stripe?" vs "Why Shopify?" → different)
        - Technology specifics (e.g. "experience with React?" vs "experience with Vue?" → different)
        - Semantic equivalents that would get the same answer despite different phrasing → same

        Respond with JSON: {{"same_answer": true}} or {{"same_answer": false}}
    """).strip()

    try:
        result = llm.complete_structured(prompt, schema)
        return bool(result.get("same_answer", False))
    except Exception:
        logger.debug("is_same_question LLM call failed", exc_info=True)
        return False
