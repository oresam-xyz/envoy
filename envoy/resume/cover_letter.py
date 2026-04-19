"""
Cover letter and freelance proposal generation — Phase 10b.

Public functions:
    generate_cover_letter(job, company_data, profile, projects, tailored_cv, llm) -> str
    generate_freelance_proposal(job, profile, projects, tailored_cv, llm) -> str

Both raise RuntimeError on LLM failure (caller should catch and fall back gracefully).
"""

from __future__ import annotations

import logging
import re
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.candidate.profile import CandidateProfile
    from envoy.llm.client import LLMClient

from envoy.llm.client import truncate_to_tokens

logger = logging.getLogger("envoy.resume.cover_letter")

_BANNED = [
    "passionate", "passion",
    "excited", "excites", "excitement", "exciting",
    "thrilled", "eager", "eagerly", "eagerness",
    "enthusiastic", "enthusiasm",
    "delighted", "honoured", "honored",
    "dynamic", "synergy", "leverage", "leveraging", "leveraged",
    "spearheaded", "team player", "fast learner",
]

# Phrase-aware surgical replacements — order matters (longer patterns first so
# "excited about" is matched before bare "excited").
_SURGICAL: list[tuple[str, str]] = [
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


def generate_cover_letter(
    job: dict,
    company_data: dict | None,
    profile: "CandidateProfile",
    projects: list[dict],
    tailored_cv: dict | None,
    llm: "LLMClient",
    grader_llm: "LLMClient | None" = None,
    quality_log: "dict | None" = None,
) -> str:
    """Generate a tailored cover letter for a specific job application.

    Args:
        job: Job row dict (title, description, company_name, …)
        company_data: Enrichment dict with glassdoor_rating, funding_stage, size, etc. (optional)
        profile: CandidateProfile with name, email, experience, etc.
        projects: Selected portfolio projects [{name, description, …}]
        tailored_cv: Already-tailored structured CV dict from tailor() — or None if
                     resume tailoring was skipped/failed. Contains summary + experience entries.
        llm: LLMClient instance

    Returns:
        Cover letter text (250–320 words, ready to paste into a form field).

    Raises:
        RuntimeError: On LLM call failure or empty result.
    """
    job_title = job.get("title", "")
    company_name = job.get("company") or job.get("company_name") or ""
    job_desc_excerpt = truncate_to_tokens(job.get("description") or "")[:2500]

    # Use local grader when available; fall back to main llm
    _grader = grader_llm or llm

    # Candidate basics from profile
    first_name = profile.preferred_name or profile.first_name or "Candidate"
    candidate_name = f"{profile.first_name} {profile.last_name}".strip() or first_name

    # Build experience context from tailored CV if available, else from profile basics
    experience_lines: list[str] = []
    if tailored_cv:
        summary = tailored_cv.get("summary", "")
        if summary:
            experience_lines.append(f"Summary: {summary}")
        for entry in tailored_cv.get("experience", [])[:3]:
            role = entry.get("role", "")
            company = entry.get("company", "")
            bullets = entry.get("bullets", [])[:3]
            if not bullets:
                continue  # skip entries with no detail — prevents model filling gaps with invented content
            bullet_text = "; ".join(bullets)
            experience_lines.append(f"{company}: {role} — {bullet_text}")
    else:
        if profile.current_company:
            experience_lines.append(f"Currently at: {profile.current_company}")
        if profile.years_of_experience:
            experience_lines.append(f"Years of experience: {profile.years_of_experience}")

    experience_text = "\n".join(experience_lines) if experience_lines else "(not provided)"

    # Projects context
    project_lines = []
    for p in projects:
        name = p.get("name", "")
        desc = (p.get("description") or "")[:150]
        project_lines.append(f"- {name}: {desc}")
    projects_text = "\n".join(project_lines) if project_lines else "(none)"

    # Company enrichment context
    company_context_lines = []
    if company_data:
        if company_data.get("glassdoor_rating"):
            company_context_lines.append(f"Glassdoor rating: {company_data['glassdoor_rating']}/5")
        if company_data.get("funding_stage"):
            company_context_lines.append(f"Funding stage: {company_data['funding_stage']}")
        if company_data.get("size"):
            company_context_lines.append(f"Company size: {company_data['size']}")
    company_context = "\n".join(company_context_lines) if company_context_lines else "(not available)"

    prompt = (
        "BEFORE WRITING ANYTHING, read all constraints below. Violating any one of them "
        "makes the entire letter wrong.\n\n"
        "CONSTRAINT 1 — OPENING: The very first word of the letter body (after "
        "'Dear Hiring Manager,') must NOT be 'I'. Do not begin with any variant of "
        "'I am [emotion/action] to apply', 'I would like', 'I am writing', etc. "
        "Start with a sentence about the role, the company, or a concrete observation.\n\n"
        "CONSTRAINT 1b — NO JD COPYING: The opening sentence must NOT restate or "
        "paraphrase the job description's own language, duties, or requirements. "
        "Do not open with the job's listed responsibilities as if they describe you. "
        "Wrong: 'Design and implement platform solutions...' (lifted from JD requirements). "
        "Right: an observation about the company, the problem space, or a specific connection "
        "between your experience and what this role demands.\n\n"
        "CONSTRAINT 1c — GRAMMATICALLY COMPLETE PHRASES: Every sentence must be "
        "grammatically correct. Specifically: after avoiding banned words, do not produce "
        "broken constructions like 'I am ready about joining' — use 'I look forward to joining' "
        "or 'I would welcome the opportunity to join' instead.\n\n"
        "CONSTRAINT 2 — BANNED WORDS: The following words must not appear anywhere "
        "in the letter — not even once: passionate, excited, thrilled, eager, delighted, "
        "honoured, dynamic, synergy, leverage, spearheaded, team player, fast learner. "
        "This includes ALL forms: 'excite', 'exciting', 'excitement', 'eagerly', etc. "
        "Check every sentence for these before finishing.\n\n"
        "CONSTRAINT 3b — PORTFOLIO ≠ EMPLOYER WORK: PERSONAL PORTFOLIO PROJECTS were "
        "built independently, outside of any employment. You must NEVER write phrases like "
        "'At [Employer], I built [Portfolio Project]' or attribute a portfolio project to "
        "an employer. Employer work and portfolio projects are completely separate and must "
        "be described as such.\n\n"
        "CONSTRAINT 3 — NO INVENTED FACTS: Do NOT invent metrics, percentages, "
        "quantities, outcomes, or technical work not explicitly stated in the sources. "
        "Examples of what is WRONG: '30% reduction in testing time'; "
        "'created a distributed cache layer'; 'led the migration'. "
        "If a bullet says 'Migrated services to AWS', you may say that — but you may NOT "
        "infer or embellish any outcome, method, or result beyond what is literally written.\n\n"
        "CONSTRAINT 4 — EXACT COMPANY NAMES: Use company names exactly as written in "
        "WORK EXPERIENCE. Do not alter, abbreviate, or rename any company.\n\n"
        "CONSTRAINT 5 — NO OVERCLAIMING: Do not claim more years of experience than "
        "stated in WORK EXPERIENCE. Do not claim skills or tools not present in "
        "WORK EXPERIENCE or PORTFOLIO PROJECTS.\n\n"
        "CONSTRAINT 6 — REQUIREMENT COVERAGE: Before writing the letter, identify "
        "the top 5–8 explicit technical requirements or qualifications from the JD. "
        "The letter MUST address each one — either by referencing directly relevant "
        "experience from WORK EXPERIENCE or PORTFOLIO PROJECTS, or by honestly "
        "acknowledging that your experience is adjacent (e.g. 'I have not worked "
        "directly with X but have applied the same principles through Y'). Do NOT "
        "silently omit requirements the JD explicitly calls out. Do NOT claim "
        "experience with a tool or technique not present in WORK EXPERIENCE or "
        "PORTFOLIO PROJECTS — acknowledge the gap honestly instead.\n\n"
        "---\n\n"
        f"Write a cover letter for the following job application.\n\n"
        f"JOB TITLE: {job_title}\n"
        f"COMPANY: {company_name}\n"
        f"JOB DESCRIPTION EXCERPT:\n{job_desc_excerpt}\n\n"
        f"CANDIDATE NAME: {candidate_name}\n"
        f"WORK EXPERIENCE (roles held at employers):\n{experience_text}\n\n"
        f"PERSONAL PORTFOLIO PROJECTS (independent projects, NOT done at any employer):\n"
        f"{projects_text}\n\n"
        f"COMPANY DATA:\n{company_context}\n\n"
        "LETTER STRUCTURE (follow exactly):\n"
        f"0. Header: Dear Hiring Manager,\n\n"
        "1. Opening paragraph: a specific hook referencing something concrete from the job "
        "description or company data — not generic enthusiasm. Remember: first word is NOT 'I'.\n"
        "2. Middle paragraph: 2–3 concrete highlights drawn ONLY from WORK EXPERIENCE and "
        "PERSONAL PORTFOLIO PROJECTS above. Keep them clearly separate — do NOT attribute "
        "a portfolio project to an employer, and do NOT attribute employer work to a project.\n"
        "3. Closing paragraph: why this role is a strong mutual fit; clear call to action.\n"
        f"4. Sign-off exactly: Regards,\\n{first_name}\n\n"
        "OTHER CONSTRAINTS:\n"
        "- 250–320 words total. Each paragraph must have at least 3 sentences.\n"
        "- Do NOT associate a portfolio project with any employer.\n"
        "- Do NOT use placeholder brackets like [Company Name].\n"
        "- Write in first person, professional but natural tone.\n"
        "- Vary sentence length and structure throughout the letter. Do not write strings of "
        "back-to-back sentences with the same length and pattern. Mix shorter punchy sentences "
        "with longer ones to create natural rhythm.\n"
    )

    system = (
        "You are a professional cover letter writer. "
        "Output only the cover letter text — no preamble, no commentary, no JSON. "
        "Start with 'Dear Hiring Manager,' then the body paragraphs."
    )

    def _check_banned(t: str) -> list[str]:
        t_lower = t.lower()
        return [w for w in _BANNED if re.search(r'\b' + re.escape(w) + r'\b', t_lower)]

    def _check_opener(t: str) -> bool:
        """True if letter body starts with 'I' (bad)."""
        body = t.split("Dear Hiring Manager,")[-1].strip()
        return body.startswith("I ")

    def _check_signoff(t: str, name: str) -> bool:
        """True if sign-off is correct."""
        return f"Regards,\n{name}" in t or f"Regards,\n {name}" in t

    def _grade_letter_quality(full_text: str, opening: str, jd_excerpt: str) -> str | None:
        """Use LLM to check opening paragraph for JD-copying/grammar, and the full
        letter for monotonous prose.

        Returns a violation description string, or None if the letter is clean.
        Only called on attempt 0 to avoid spending an extra LLM call on the retry.
        """
        grade_prompt = (
            "You are a cover letter quality checker. Check the content below for violations. "
            "Stop at the first violation found.\n\n"
            f"JOB DESCRIPTION EXCERPT:\n{jd_excerpt}\n\n"
            f"OPENING PARAGRAPH:\n{opening}\n\n"
            f"FULL LETTER BODY:\n{full_text}\n\n"
            "VIOLATION 1 — JD COPYING: The opening paragraph restates, paraphrases, or closely "
            "mirrors wording from the job description as if those words describe the candidate. "
            "This includes starting with the job's listed duties or requirements.\n\n"
            "VIOLATION 2 — GRAMMAR: Any sentence is grammatically broken — e.g. 'I am ready about "
            "joining' (should be 'I look forward to joining'), dangling phrases, or incomplete "
            "constructions caused by word substitution.\n\n"
            "VIOLATION 3 — MONOTONOUS PROSE: The full letter is written in mechanically uniform "
            "sentences — nearly identical length throughout and the same subject-verb-object pattern "
            "— making it read as robotic rather than natural professional writing. Flag only if the "
            "uniformity is pervasive (at least 2 of the 3 body paragraphs affected). Check this "
            "last, after violations 1 and 2.\n\n"
            "VIOLATION 4 — MISSING REQUIREMENTS: The JD explicitly calls out specific technical "
            "requirements or qualifications (tools, languages, frameworks, certifications) that the "
            "letter neither addresses with relevant experience NOR honestly acknowledges as a gap. "
            "Only flag if at least 2 distinct JD requirements are completely absent from the letter "
            "with no acknowledgement — a letter that covers most requirements and honestly flags "
            "gaps should pass.\n\n"
            "If any violation is present, return "
            "{\"pass\": false, \"violation\": \"<specific description>\"}.\n"
            "If none are present, return {\"pass\": true, \"violation\": \"\"}.\n"
            "Return JSON only."
        )
        schema = {"pass": True, "violation": "string"}
        try:
            result = _grader.complete_structured(grade_prompt, schema)
            if not result.get("pass", True):
                return (result.get("violation") or "Cover letter quality issue").strip()
        except Exception:
            logger.debug("Cover letter grader failed — skipping", exc_info=True)
        return None

    for attempt in range(2):
        try:
            text = llm.complete(prompt, system=system)
        except Exception as exc:
            raise RuntimeError(f"LLM call failed during cover letter generation: {exc}") from exc

        text = text.strip()
        if not text:
            raise RuntimeError("LLM returned empty cover letter")

        violations = _check_banned(text)
        bad_opener = _check_opener(text)
        bad_signoff = not _check_signoff(text, first_name)

        # On first attempt only, also check for JD-lifting / grammar / prose quality.
        jd_violation: str | None = None
        if attempt == 0 and not violations and not bad_opener and not bad_signoff:
            body = text.split("Dear Hiring Manager,")[-1].strip()
            paragraphs = [p.strip() for p in body.split("\n\n") if p.strip()]
            opening = paragraphs[0] if paragraphs else body[:300]
            jd_violation = _grade_letter_quality(body, opening, job_desc_excerpt)

        if not violations and not bad_opener and not bad_signoff and not jd_violation:
            break

        if attempt == 0:
            feedback_parts = []
            if violations:
                feedback_parts.append(
                    f"BANNED WORDS FOUND — remove every instance of: {', '.join(violations)}"
                )
            if bad_opener:
                feedback_parts.append(
                    "OPENER VIOLATION — the letter body must not begin with 'I'. "
                    "Rewrite the opening sentence to start with something other than 'I'."
                )
            if bad_signoff:
                feedback_parts.append(
                    f"SIGN-OFF WRONG — it must be exactly: Regards,\\n{first_name}  "
                    f"(first name '{first_name}' only, no surname, no title)"
                )
            if jd_violation:
                feedback_parts.append(
                    f"OPENING QUALITY VIOLATION — {jd_violation}. "
                    "Rewrite the opening paragraph so it does not copy the JD's language "
                    "and is grammatically correct. Start with an observation from your own "
                    "perspective, not a restatement of the job's requirements."
                )
            retry_prompt = (
                f"The cover letter below has the following violations that MUST be fixed:\n"
                f"{chr(10).join('- ' + p for p in feedback_parts)}\n\n"
                f"Rewrite the letter fixing ONLY these violations. "
                f"Do not change anything else.\n\n"
                f"ORIGINAL LETTER:\n{text}"
            )
            prompt = retry_prompt
            logger.warning(
                "Cover letter violations on attempt %d: %s",
                attempt + 1,
                ", ".join(
                    violations
                    + (["bad_opener"] if bad_opener else [])
                    + (["bad_signoff"] if bad_signoff else [])
                    + (["jd_lifting"] if jd_violation else [])
                ),
            )
        else:
            logger.warning("Cover letter still has violations after retry — applying surgical replacements")
            for pattern, replacement in _SURGICAL:
                text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)

    # Deterministically enforce sign-off (cover letter uses first name only)
    text = re.sub(r'Regards,\s*\n\s*.+', f'Regards,\n{first_name}', text, flags=re.IGNORECASE)

    # Deterministically fix corrupted company names using fuzzy replacement.
    # The model frequently mutates proper nouns — we know the correct names from the CV.
    if tailored_cv:
        from difflib import SequenceMatcher
        known_companies = [
            e.get("company", "") for e in tailored_cv.get("experience", [])
            if e.get("company")
        ]
        words = re.split(r'(\s+)', text)
        # Rebuild word by word; for each N-gram that roughly matches a known name, replace it
        for company in known_companies:
            company_words = company.split()
            n = len(company_words)
            for i in range(len(words) - n * 2 + 1):
                # Build candidate from every other token (words split preserves whitespace tokens)
                chunk_tokens = words[i:i + n * 2 - 1:2]
                candidate = " ".join(chunk_tokens)
                ratio = SequenceMatcher(None, candidate.lower(), company.lower()).ratio()
                if ratio >= 0.75 and candidate.lower() != company.lower():
                    logger.debug("Correcting company name: %r → %r (ratio=%.2f)", candidate, company, ratio)
                    words[i] = company
                    for j in range(1, n * 2 - 1):
                        words[i + j] = ""
        text = "".join(words)
        text = re.sub(r' {2,}', ' ', text)

    # Record quality grade for the caller
    if quality_log is not None:
        _final_violations = _check_banned(text)
        _final_opener = _check_opener(text)
        _final_signoff = not _check_signoff(text, first_name)
        _passed = not jd_violation and not _final_violations and not _final_opener and not _final_signoff
        quality_log["cover_letter"] = {
            "passed": _passed,
            "attempts": attempt + 1,
            "violation": (
                jd_violation
                or (", ".join(_final_violations) if _final_violations else None)
                or ("bad_opener" if _final_opener else None)
                or ("bad_signoff" if _final_signoff else None)
            ),
        }

    return text


_PLATFORM_LABELS: dict[str, str] = {
    "peopleperhour": "PeoplePerHour",
    "upwork": "Upwork",
    "freelancer": "Freelancer.com",
    "twine": "Twine",
    "truelancer": "Truelancer",
}

_QUESTION_PATTERNS = re.compile(
    r"(?i)^(?:please\s+(?:tell|describe|explain|share|outline|provide|include|mention|list)|"
    r"(?:can|could|would)\s+you\s+(?:tell|describe|explain|share|outline|provide|include|mention)|"
    r"what\s+is\s+your\s+(?:approach|experience|background|process|methodology|strategy)|"
    r"how\s+(?:would|will|do)\s+you)"
)


def _extract_brief_questions(description: str) -> list[str]:
    """Extract explicit questions or asks embedded in a project brief.

    Looks for sentences that invite a freelancer response — questions ending
    in '?' or imperative asks like "Please describe your approach to X".
    Capped at 5 to avoid prompt bloat.
    """
    questions: list[str] = []
    # Split on newlines and sentence boundaries
    for line in re.split(r"[\n.!]", description):
        stripped = re.sub(r"^[\s•\-\*\d\.]+", "", line).strip()
        if len(stripped) < 20:
            continue
        if stripped.endswith("?") or _QUESTION_PATTERNS.match(stripped):
            questions.append(stripped.rstrip("?") + ("?" if stripped.endswith("?") else ""))
    # Deduplicate while preserving order
    seen: set[str] = set()
    unique: list[str] = []
    for q in questions:
        key = q.lower()
        if key not in seen:
            seen.add(key)
            unique.append(q)
    return unique[:5]


def generate_freelance_proposal(
    job: dict,
    profile: "CandidateProfile",
    projects: list[dict],
    tailored_cv: dict | None,
    llm: "LLMClient",
    grader_llm: "LLMClient | None" = None,
    quality_log: "dict | None" = None,
) -> str:
    """Generate a freelance proposal for a project listing (PPH, Freelancer, Twine, Truelancer).

    Distinct from generate_cover_letter — this is a pitch, not a job application
    letter.  Uses the poster's name as the greeting.  Leads with a concrete
    delivery approach, answers any explicit questions in the brief, then
    supports with relevant evidence.

    Args:
        job: Job row dict (title, description, company — poster's username/name,
             source — platform key e.g. "peopleperhour")
        profile: CandidateProfile
        projects: Selected portfolio projects
        tailored_cv: Tailored structured CV dict, or None
        llm: LLMClient instance

    Returns:
        Proposal text (200–300 words), ready to paste into the platform.

    Raises:
        RuntimeError: On LLM call failure or empty result.
    """
    _grader = grader_llm or llm

    job_title = job.get("title", "")
    poster_name = job.get("company") or job.get("company_name") or ""
    greeting = f"Dear {poster_name}," if poster_name else "Hi,"
    platform_label = _PLATFORM_LABELS.get(job.get("source") or "", "a freelance platform")

    # Use a larger excerpt so requirements and embedded questions are visible to the LLM.
    job_desc_excerpt = truncate_to_tokens(job.get("description") or "")[:1500]
    brief_questions = _extract_brief_questions(job_desc_excerpt)

    first_name = profile.preferred_name or profile.first_name or "Sam"
    candidate_name = f"{profile.first_name} {profile.last_name}".strip() or first_name

    # Experience context from tailored CV
    experience_lines: list[str] = []
    if tailored_cv:
        for entry in tailored_cv.get("experience", [])[:3]:
            role = entry.get("role", "")
            company = entry.get("company", "")
            bullets = entry.get("bullets", [])[:2]
            if not bullets:
                continue
            experience_lines.append(f"{company}: {role} — {'; '.join(bullets)}")
    experience_text = "\n".join(experience_lines) if experience_lines else "(not provided)"

    project_lines = [
        f"- {p.get('name', '')}: {(p.get('description') or '')[:120]}"
        for p in projects
    ]
    projects_text = "\n".join(project_lines) if project_lines else "(none)"

    prompt = (
        "BEFORE WRITING ANYTHING, read all constraints below.\n\n"
        f"CONSTRAINT 1 — FORMAT: This is a FREELANCE PROPOSAL on {platform_label}, not a job "
        "application letter. Do NOT use corporate HR phrases. Do NOT mention attaching a CV "
        "or resume. Do NOT suggest scheduling an interview. Do NOT say 'joining your team' "
        "or 'Dear Hiring Manager'. Write like a capable freelancer speaking directly to a client.\n\n"
        "CONSTRAINT 2 — GREETING: The very first line must be the greeting provided. "
        "Do not alter it.\n\n"
        "CONSTRAINT 3 — BANNED WORDS: passionate, excited, thrilled, eager, delighted, "
        "honoured, dynamic, synergy, leverage, spearheaded, team player, fast learner. "
        "Do not use any form of these words.\n\n"
        "CONSTRAINT 4 — NO INVENTED FACTS: Do not invent metrics, percentages, or technical "
        "work not stated in the sources below. Only claim skills and experience explicitly present "
        "in WORK EXPERIENCE or PORTFOLIO PROJECTS.\n\n"
        "CONSTRAINT 5 — PORTFOLIO ≠ EMPLOYER: Personal portfolio projects were built "
        "independently. Never attribute a portfolio project to an employer.\n\n"
        "CONSTRAINT 6 — APPROACH OVER BIOGRAPHY: The proposal must explain HOW you would "
        "tackle this specific project — architecture choices, tools, or delivery method — "
        "not just that you have relevant experience. Generic claims without a concrete approach "
        "are not acceptable.\n\n"
        "CONSTRAINT 7 — FIRST PERSON ONLY: Write as 'I' throughout. Never use 'we' to mean "
        "yourself and the client together. Never write as if already hired or contracted — "
        "no 'we'll build', 'you'll receive', 'we will deliver'. You are pitching. "
        "Frame deliverables as 'I will deliver' or 'I propose to' — not as a done deal.\n\n"
        "CONSTRAINT 8 — NATURAL PROSE: Vary sentence length and structure. Do not write "
        "back-to-back sentences that are all the same length and follow the same pattern. "
        "Mix shorter, direct sentences with longer explanatory ones for natural rhythm.\n\n"
        "---\n\n"
        f"Write a freelance proposal for this {platform_label} project.\n\n"
        f"PROJECT TITLE: {job_title}\n"
        f"PROJECT DESCRIPTION:\n{job_desc_excerpt}\n\n"
    )

    if brief_questions:
        q_list = "\n".join(f"  - {q}" for q in brief_questions)
        prompt += (
            f"QUESTIONS FROM THE BRIEF (answer every one of these directly in the proposal):\n"
            f"{q_list}\n\n"
        )

    prompt += (
        f"CANDIDATE NAME: {candidate_name}\n"
        f"WORK EXPERIENCE:\n{experience_text}\n\n"
        f"PERSONAL PORTFOLIO PROJECTS (independent, not done at any employer):\n{projects_text}\n\n"
        "PROPOSAL STRUCTURE:\n"
        f"0. Greeting: {greeting}\n\n"
        "1. Opening (1–2 sentences): Name the specific deliverable you'll build and one key "
        "technical decision relevant to this project. First word must NOT be 'I'. "
        "Do not restate the job title verbatim.\n"
        "2. Approach (2–3 sentences): Concretely describe HOW you'd tackle the core "
        "technical challenge — specific tools, architecture choices, or delivery method for "
        "THIS project. Do not write generic statements like 'I will use best practices'.\n"
        "3. Evidence (1–2 sentences): One specific past project or role where you solved a "
        "closely related problem. Name the context and a concrete outcome if available.\n"
    )

    if brief_questions:
        prompt += (
            "4. Answers: Address each question from the brief in turn. "
            "One short paragraph per question, direct and specific. Do not skip any.\n"
            f"5. Sign-off exactly: Regards,\\n{first_name}\n\n"
            "OTHER: 200–350 words total (use the higher end when answering brief questions). "
            "Conversational but professional. No brackets, no placeholders, no filler phrases.\n"
        )
    else:
        prompt += (
            "4. Close (1 sentence): State what they'll receive and invite a natural next step.\n"
            f"5. Sign-off exactly: Regards,\\n{first_name}\n\n"
            "OTHER: 200–250 words total. Conversational but professional. "
            "No brackets, no placeholders, no filler phrases.\n"
        )

    system = (
        f"You are writing a freelance proposal for a {platform_label} project. "
        "Output only the proposal text — no preamble, no commentary. "
        f"Start with '{greeting}' then the body."
    )

    for attempt in range(2):
        try:
            text = llm.complete(prompt, system=system)
        except Exception as exc:
            raise RuntimeError(f"LLM call failed during proposal generation: {exc}") from exc

        text = text.strip()
        if not text:
            raise RuntimeError("LLM returned empty proposal")

        violations = [w for w in _BANNED if re.search(r'\b' + re.escape(w) + r'\b', text.lower())]
        if not violations:
            break

        if attempt == 0:
            logger.warning("PPH proposal violations on attempt 1: %s", ", ".join(violations))
            prompt = (
                f"The proposal below contains banned words that must be removed: "
                f"{', '.join(violations)}\n\n"
                f"Rewrite fixing only these violations:\n\n{text}"
            )
        else:
            logger.warning("PPH proposal still has violations after retry — applying surgical replacements")
            for pattern, replacement in _SURGICAL:
                text = re.sub(pattern, replacement, text, flags=re.IGNORECASE)

    # Enforce sign-off
    text = re.sub(r'Regards,\s*\n\s*.+', f'Regards,\n{first_name}', text, flags=re.IGNORECASE)

    # LLM quality check: client voice, brief copying, grammar, hallucinated attribution
    jd_violation: str | None = None

    # Build known-employers list from experience so the grader can verify attribution
    _known_employers = []
    if tailored_cv:
        for _e in tailored_cv.get("experience", []):
            _co = _e.get("company", "").strip()
            _bullets = _e.get("bullets", [])
            if _co:
                _known_employers.append(f"{_co}: {'; '.join(_bullets[:3])}")
    _known_employers_text = (
        "\n".join(_known_employers) if _known_employers
        else "(not provided — treat any employer attribution with suspicion)"
    )

    _grade_prompt = (
        "You are a freelance proposal quality checker. Check for violations. Stop at first found.\n\n"
        f"PROJECT BRIEF EXCERPT:\n{job_desc_excerpt}\n\n"
        f"CANDIDATE'S ACTUAL WORK EXPERIENCE (source of truth):\n{_known_employers_text}\n\n"
        f"PROPOSAL:\n{text}\n\n"
        "VIOLATION 1 — CLIENT VOICE: The proposal writes 'we' meaning the contractor and client "
        "together, or uses contracted tone ('we'll build', 'you'll receive') as if already hired. "
        "The writer should pitch as 'I' only.\n\n"
        "VIOLATION 2 — BRIEF COPYING: The opening restates or closely paraphrases the project "
        "brief as if those words describe the contractor.\n\n"
        "VIOLATION 3 — GRAMMAR: Any sentence is grammatically broken.\n\n"
        "VIOLATION 4 — HALLUCINATED ATTRIBUTION: The proposal attributes specific work, a project, "
        "or a task to an employer that is NOT listed in CANDIDATE'S ACTUAL WORK EXPERIENCE, OR claims "
        "work for a listed employer that contradicts or goes well beyond what is recorded for that "
        "employer. Personal portfolio projects claimed as employer work also count.\n\n"
        "Return {\"pass\": false, \"violation\": \"<description>\"} or "
        "{\"pass\": true, \"violation\": \"\"}. JSON only."
    )
    try:
        result = _grader.complete_structured(_grade_prompt, {"pass": True, "violation": "string"})
        if not result.get("pass", True):
            jd_violation = (result.get("violation") or "Proposal quality issue").strip()
            logger.warning("Proposal grader flagged: %s", jd_violation)
    except Exception:
        logger.debug("Proposal grader failed — skipping", exc_info=True)

    # Record quality grade for the caller
    if quality_log is not None:
        _final_violations = [w for w in _BANNED if re.search(r'\b' + re.escape(w) + r'\b', text.lower())]
        quality_log["cover_letter"] = {
            "passed": not jd_violation and not _final_violations,
            "attempts": attempt + 1,
            "violation": jd_violation or (", ".join(_final_violations) if _final_violations else None),
        }

    return text
