"""
Resume tailoring — Phase 4a.1

Two public functions:
    select_projects(portfolio_items, job, llm) -> list[dict]
    tailor(structured, job, company_data, projects, llm) -> dict
"""

from __future__ import annotations

import copy
import logging
import re
from typing import TYPE_CHECKING

def _jaccard(a: str, b: str) -> float:
    """Word-level Jaccard similarity between two strings (4+ char words only)."""
    wa = set(re.findall(r'\b\w{4,}\b', a.lower()))
    wb = set(re.findall(r'\b\w{4,}\b', b.lower()))
    if not wa and not wb:
        return 1.0
    if not wa or not wb:
        return 0.0
    return len(wa & wb) / len(wa | wb)

if TYPE_CHECKING:
    from envoy.llm.client import LLMClient

from envoy.llm.client import truncate_to_tokens

logger = logging.getLogger("envoy.resume.tailor")

# Keywords that identify a project as belonging to a given domain.
# Projects are pre-filtered before the LLM sees them, so the model
# never has to reason about why a Discord bot is irrelevant to an ML job.
_DOMAIN_KEYWORDS: dict[str, list[str]] = {
    "ai_ml": [
        "pytorch", "tensorflow", "keras", "sklearn", "scikit",
        "transformers", "llm", "rag", "embedding", "vector", "nlp",
        "ollama", "mistral", "nomic", "gpt", "bert", "diffusion",
        "machine learning", "deep learning", "neural", "model training",
        "flash attention", "bpe", "tokeniz", "agent", "mcp",
    ],
    "backend": [
        "spring boot", "fastapi", "flask", "django", "express", "node",
        "rest", "graphql", "kafka", "rabbitmq", "grpc", "postgresql",
        "mysql", "mongodb", "redis", "sqlite", "aws", "gcp", "azure",
        "docker", "kubernetes", "microservice", "api", "server",
        "java", "golang", "go ", "rust", "c++", "distributed",
        "database", "cache", "caching", "http", "websocket",
    ],
    "frontend": [
        "react", "vue", "angular", "svelte", "next", "nuxt",
        "typescript", "javascript", "css", "html", "tailwind",
        "remotion", "phaser", "bevy", "tauri", "electron",
    ],
    "data": [
        "pandas", "spark", "airflow", "dbt", "etl", "pipeline",
        "warehouse", "bigquery", "redshift", "snowflake", "tableau",
        "matplotlib", "seaborn", "jupyter",
    ],
}

_JOB_DOMAIN_SIGNALS: dict[str, list[str]] = {
    "ai_ml": [
        "machine learning", "ml ", " ai ", "artificial intelligence",
        "deep learning", "llm", "nlp", "data science", "neural",
        "model training", "computer vision", "generative",
    ],
    "backend": [
        "backend", "back-end", "api", "microservice", "java", "python",
        "golang", "rust", "spring", "node", "platform engineer", "sre",
        "devops", "infrastructure", "cloud engineer",
    ],
    "frontend": [
        "frontend", "front-end", "react", "vue", "angular", "ui engineer",
        "web developer", "javascript", "typescript",
    ],
    "data": [
        "data engineer", "data analyst", "analytics engineer",
        "etl", "pipeline engineer", "bi developer",
    ],
}


def _detect_job_domain(job: dict) -> str | None:
    """Detect the primary domain of a job from its title and description."""
    text = f"{job.get('title', '')} {job.get('description', '')}".lower()
    for domain, signals in _JOB_DOMAIN_SIGNALS.items():
        if any(s in text for s in signals):
            return domain
    return None


def _project_matches_domain(item: dict, domain: str) -> bool:
    """Return True if the project's tech stack contains domain keywords.

    Intentionally checks tech_stack only — not description — so that incidental
    mentions of words like 'server', 'api', or 'http' in a project narrative
    don't cause false positives.
    """
    tech = item.get("tech_stack") or []
    if isinstance(tech, str):
        tech = [tech]
    tech_str = " ".join(tech).lower()
    return any(kw in tech_str for kw in _DOMAIN_KEYWORDS.get(domain, []))


def select_projects(
    portfolio_items: list[dict],
    job: dict,
    llm: "LLMClient",
) -> list[dict]:
    """Select the ≤3 most relevant portfolio projects for a given job.

    Returns render-ready dicts: {year, name, url, description}.
    Returns [] on LLM failure or empty portfolio.
    """
    if not portfolio_items:
        return []

    # Pre-filter by job domain so the LLM never reasons about irrelevant projects.
    domain = _detect_job_domain(job)
    if domain and domain in _DOMAIN_KEYWORDS:
        domain_keywords = _DOMAIN_KEYWORDS[domain]
        def _relevance_score(item: dict) -> int:
            tech = item.get("tech_stack") or []
            if isinstance(tech, str):
                tech = [tech]
            tech_str = " ".join(tech).lower()
            score = sum(1 for kw in domain_keywords if kw in tech_str)
            score += 2 if item.get("favorite") else 0
            return score

        domain_items = [it for it in portfolio_items if _project_matches_domain(it, domain)]
        # Sort so most domain-relevant (by keyword count) appear first — helps LLM choose well
        domain_items.sort(key=_relevance_score, reverse=True)
        candidates = domain_items if domain_items else portfolio_items
        logger.debug(
            "select_projects: domain=%s, %d/%d projects pass pre-filter (top: %s)",
            domain, len(candidates), len(portfolio_items),
            [c.get("title") for c in candidates[:5]],
        )
    else:
        candidates = portfolio_items

    lines = []
    for idx, item in enumerate(candidates):
        tech = item.get("tech_stack") or []
        if isinstance(tech, list):
            tech = ", ".join(tech)
        favourite = " [FAVOURITE]" if item.get("favorite") else ""
        # description is the short CV-facing text; fall back to readme excerpt if not set.
        desc = (item.get("description") or item.get("readme") or "")[:150]
        lines.append(
            f"{idx}. {item.get('title', 'Untitled')}{favourite}\n"
            f"   Tech: {tech}\n"
            f"   {desc}"
        )
    projects_text = "\n".join(lines)

    job_title = job.get("title", "")
    job_desc = truncate_to_tokens(job.get("description") or "")[:500]

    prompt = (
        f"Job title: {job_title}\n"
        f"Job description excerpt:\n{job_desc}\n\n"
        f"Portfolio projects (numbered 0..{len(portfolio_items) - 1}):\n"
        f"{projects_text}\n\n"
        "STEP 1 — Identify the job's primary domain from: ai_ml, backend, frontend, data, devops, other.\n\n"
        "STEP 2 — For each project, decide if its primary purpose is directly in that domain:\n"
        "- ai_ml domain: project must involve model training, transformers, embeddings, RAG, "
        "LLM inference, or agent architectures. Projects that are games, Discord bots, promo "
        "videos, TypeScript/DDD exercises, CLI utilities, or general CRUD apps are NOT relevant "
        "for ai_ml jobs — do NOT select them even if they use Python or TypeScript.\n"
        "- backend domain: project must involve APIs, databases, distributed systems, or server logic.\n"
        "- frontend domain: project must involve UI, component libraries, or interactive rendering.\n"
        "If a project is a game, Discord bot, promotional video, or general-purpose tool "
        "unrelated to the job domain, do NOT select it — even if it uses the same language.\n\n"
        "STEP 3 — Select the indices of the ≤3 MOST relevant projects. "
        "Prefer FAVOURITE-marked projects on ties. "
        "Return fewer than 3 if fewer are genuinely relevant.\n\n"
        "Return JSON only: {\"selected_indices\": [...]}"
    )

    schema = {"selected_indices": [0]}

    try:
        result = llm.complete_structured(prompt, schema)
        indices = result.get("selected_indices", [])
        if not isinstance(indices, list):
            return []
        indices = [
            i for i in indices
            if isinstance(i, int) and 0 <= i < len(candidates)
        ]
        indices = indices[:3]
    except Exception as _exc:
        logger.warning("select_projects LLM call failed", exc_info=True)
        return []

    render_items = []
    for i in indices:
        item = candidates[i]
        year = ""
        if item.get("start_date"):
            year = str(item["start_date"])[:4]
        render_items.append({
            "year": year,
            "name": item.get("title", ""),
            "url": item.get("url") or "",
            # description is the short CV-facing text; fall back to readme excerpt if needed.
            "description": (item.get("description") or item.get("readme") or "")[:200],
        })

    return render_items


_BANNED_SUMMARY_WORDS = (
    "passionate", "excited", "thrilled", "eager", "dynamic",
    "synergy", "leverage", "spearheaded", "delighted",
)

_SUMMARY_MAX_ATTEMPTS = 3


def _build_candidate_context(structured: dict) -> str:
    """Build a factual ground-truth block from structured resume for the LLM.

    Includes skills (if present), current summary, and all experience bullets so
    the model knows exactly what it is and isn't allowed to claim.
    """
    lines: list[str] = []
    skills = structured.get("skills")
    if skills:
        skills_str = ", ".join(skills) if isinstance(skills, list) else str(skills)
        lines.append(f"Skills: {skills_str}")
    if structured.get("summary"):
        lines.append(f"Current summary: {structured['summary']}")
    for exp in structured.get("experience") or []:
        header = f"{exp.get('role', '')} at {exp.get('company', '')}"
        lines.append(f"\nExperience — {header}:")
        for b in exp.get("bullets") or []:
            lines.append(f"  • {b}")
    return "\n".join(lines)


def _build_summary_prompt(
    job_title: str,
    job_desc: str,
    candidate_context: str,
    prior_violation: str | None = None,
) -> str:
    violation_block = (
        f"\nPREVIOUS ATTEMPT WAS REJECTED — specific violation:\n{prior_violation}\n"
        "Fix ONLY this violation. Do not change anything else.\n"
    ) if prior_violation else ""

    return (
        f"Job title: {job_title}\n"
        f"Job description excerpt:\n{job_desc}\n\n"
        f"CANDIDATE BACKGROUND (the ONLY facts you may use):\n{candidate_context}\n"
        f"{violation_block}\n"
        "Write a tailored resume summary for this job.\n\n"
        "RULES — all must be satisfied:\n"
        "1. 1–3 sentences, ≤60 words total.\n"
        "2. Every claim must be directly evidenced by the candidate background above. "
        "Do NOT invent skills, tools, domains, or responsibilities not listed there.\n"
        "3. Do NOT mention any company name.\n"
        "4. Do NOT adopt the job title as the candidate's current identity. "
        "The candidate is APPLYING for this role. Do not open 'Experienced [Job Title]' "
        "or write as if they already hold this position.\n"
        "5. Do NOT lift phrases from the job description. "
        "Wrong: repeating the JD's own words back as if they describe the candidate.\n"
        "6. Base seniority language on the candidate's actual years and role level shown above.\n"
        f"7. BANNED WORDS — never use: {', '.join(_BANNED_SUMMARY_WORDS)}.\n"
        "8. MUST DIFFER from the Current summary above — do not echo it back verbatim or near-verbatim. "
        "Specifically name 1–2 technologies or skills from the candidate background that are most relevant "
        "to this particular job. Generic summaries that could apply to any role are not acceptable.\n"
        "9. NATURAL PROSE: Write with varied sentence length and structure. Do not string together "
        "identical-length attribute clauses ('8 years of X. Strong in Y. Skilled with Z.'). Mix a "
        "longer contextual sentence with a shorter, punchier one — or vice versa. The summary should "
        "read as natural professional writing, not a list of facts.\n\n"
        "Return JSON only: {\"summary\": \"...\"}"
    )


def _grade_summary(
    summary: str,
    job_title: str,
    job_desc: str,
    candidate_context: str,
    llm: "LLMClient",
    grader_llm: "LLMClient | None" = None,
) -> tuple[bool, str]:
    """Grade a generated summary. Returns (passed, violation_description).

    Checks deterministically first (word count, banned words), then uses the
    LLM for hallucination and JD-lifting detection.
    """
    # Deterministic checks
    words = summary.split()
    if len(words) > 65:
        return False, f"Too long: {len(words)} words (limit 60)."

    for banned in _BANNED_SUMMARY_WORDS:
        if banned in summary.lower():
            return False, f"Contains banned word: '{banned}'."

    # LLM grader
    grade_prompt = (
        f"You are a strict resume quality checker.\n\n"
        f"Job title: {job_title}\n"
        f"Job description excerpt:\n{job_desc}\n\n"
        f"CANDIDATE BACKGROUND (ground truth):\n{candidate_context}\n\n"
        f"Generated summary to check:\n\"{summary}\"\n\n"
        "Check for ALL of the following violations. Stop at the first one found.\n\n"
        "VIOLATION A — Hallucination: the summary claims a specific skill, tool, domain, "
        "or seniority level that is clearly and entirely absent from the candidate background above. "
        "A claim is evidenced if it appears anywhere in the skills list, role titles, or any bullet — "
        "including reasonable paraphrases (e.g. 'backend development' is evidenced by FastAPI/Django bullets). "
        "Only flag this if you are certain the claim has no basis anywhere in the background. "
        "When in doubt, do NOT flag it. "
        "Example of a genuine hallucination: claiming 'storage arrays' when the candidate has no storage experience.\n\n"
        "VIOLATION B — JD phrase lifting: the summary copies or closely paraphrases "
        "wording from the job description as if it describes the candidate. "
        "Example: the JD says 'lead complex storage solutions' and the summary "
        "says 'ready to lead complex storage solutions'.\n\n"
        "VIOLATION C — Role adoption: the summary presents the candidate as already "
        "holding the target role or opens with 'Experienced [target job title]'.\n\n"
        "VIOLATION D — Monotonous prose: every sentence follows the same structure and length, "
        "reading as a mechanical list of attribute clauses ('8 years of X. Strong in Y. Skilled with Z.'). "
        "Natural professional prose varies sentence rhythm — flag this if all sentences are structurally "
        "identical and similarly short. Check this last, after the factual violations above.\n\n"
        "If any violation is found, return {\"pass\": false, \"violation\": \"<specific description>\"}.\n"
        "If none are found, return {\"pass\": true, \"violation\": \"\"}.\n"
        "Return JSON only."
    )
    schema = {"pass": True, "violation": "string"}
    _g = grader_llm or llm
    try:
        result = _g.complete_structured(grade_prompt, schema)
        passed = bool(result.get("pass", True))
        violation = (result.get("violation") or "").strip()
        return passed, violation
    except Exception as _exc:
        logger.debug("Summary grader call failed — treating as passed", exc_info=True)
        return True, ""


def _tailor_summary(
    structured: dict,
    job_title: str,
    job_desc: str,
    llm: "LLMClient",
    grader_llm: "LLMClient | None" = None,
    quality_log: "dict | None" = None,
) -> str:
    """Generate a tailored summary, retrying up to _SUMMARY_MAX_ATTEMPTS times.

    Returns the best passing summary, or the original summary if all attempts fail.
    If quality_log is provided, writes {"summary": {passed, attempts, violation}} into it.
    """
    original = structured.get("summary", "")
    candidate_context = _build_candidate_context(structured)
    prior_violation: str | None = None

    for attempt in range(1, _SUMMARY_MAX_ATTEMPTS + 1):
        prompt = _build_summary_prompt(job_title, job_desc, candidate_context, prior_violation)
        try:
            result = llm.complete_structured(prompt, {"summary": "string"})
            candidate = (result.get("summary") or "").strip()
        except Exception as _exc:
            logger.warning("Summary generation attempt %d failed", attempt, exc_info=True)
            break

        if not candidate:
            logger.warning("Summary attempt %d returned empty string", attempt)
            continue

        # Novelty check: if word overlap with the original is ≥75% the model
        # just echoed it back. Treat this as a failure and retry with an explicit
        # differentiation demand — no LLM grader call needed.
        if original and _jaccard(candidate, original) >= 0.75:
            logger.warning(
                "Summary attempt %d too similar to original (jaccard=%.2f) for job %r — retrying",
                attempt, _jaccard(candidate, original), job_title,
            )
            prior_violation = (
                "The generated summary is nearly identical to the current summary. "
                "You MUST write something meaningfully different that highlights the 1–2 skills "
                "or technologies from the candidate background most relevant to this specific job."
            )
            continue

        passed, violation = _grade_summary(
            candidate, job_title, job_desc, candidate_context, llm, grader_llm=grader_llm
        )
        if passed:
            logger.info("Summary accepted on attempt %d for job %r", attempt, job_title)
            if quality_log is not None:
                quality_log["summary"] = {"passed": True, "attempts": attempt, "violation": None}
            return candidate

        logger.warning(
            "Summary attempt %d rejected (job=%r): %s — retrying",
            attempt, job_title, violation,
        )
        prior_violation = violation

    logger.warning(
        "All %d summary attempts failed for job %r — keeping original",
        _SUMMARY_MAX_ATTEMPTS, job_title,
    )
    if quality_log is not None:
        quality_log["summary"] = {
            "passed": False,
            "attempts": _SUMMARY_MAX_ATTEMPTS,
            "violation": prior_violation,
        }
    return original


def tailor(
    structured: dict,
    job: dict,
    company_data: dict | None,
    projects: list[dict],
    llm: "LLMClient",
    grader_llm: "LLMClient | None" = None,
    quality_log: "dict | None" = None,
) -> dict:
    """Rewrite summary and experience bullets to target the specific role.

    Returns a deep copy of structured with modified summary, bullets, and
    injected projects key.
    """
    result = copy.deepcopy(structured)

    job_title = job.get("title", "")
    job_desc = truncate_to_tokens(job.get("description") or "")[:800]

    # LLM call(s) 1+: rewrite summary with graded retry loop
    new_summary = _tailor_summary(structured, job_title, job_desc, llm, grader_llm=grader_llm, quality_log=quality_log)
    if new_summary:
        result["summary"] = new_summary

    job_text = f"{job_title} {job.get('description', '')}".lower()

    job_domain = _detect_job_domain(job)

    def _bullet_relevance(bullet: str) -> int:
        """Score a bullet by JD word overlap + domain keyword presence."""
        b = bullet.lower()
        job_words = set(re.findall(r'\b\w{4,}\b', job_text))
        bullet_words = set(re.findall(r'\b\w{4,}\b', b))
        score = len(job_words & bullet_words)
        # Domain keyword boost: a bullet containing ai_ml/backend terms for the right domain
        # gets +3 per keyword — ensures e.g. "agentic AI" leads for ML roles
        if job_domain:
            score += sum(3 for kw in _DOMAIN_KEYWORDS.get(job_domain, []) if kw in b)
        return score

    # LLM calls 2..n: per experience entry, rewrite and reorder bullets
    for entry in result.get("experience", []):
        bullets = entry.get("bullets", [])
        if not bullets:
            continue

        numbered = "\n".join(f"{i+1}. {b}" for i, b in enumerate(bullets))
        bullets_prompt = (
            f"Job: {job_title}\n"
            f"Job description excerpt:\n{job_desc}\n\n"
            f"Role: {entry.get('role', '')} at {entry.get('company', '')}\n\n"
            f"SOURCE BULLETS (these are the ONLY bullets you may use — do not add any others):\n"
            f"{numbered}\n\n"
            "Task: reorder and lightly rephrase the SOURCE BULLETS above to emphasise "
            "whichever are most relevant to the job. Drop the least relevant if there are >6.\n\n"
            "HARD RULES — violating any of these is wrong:\n"
            "1. Every output bullet must map directly to one of the numbered source bullets above.\n"
            "2. Do NOT add bullets that have no corresponding source bullet.\n"
            "3. Do NOT add technologies, tools, or responsibilities not mentioned in the source.\n"
            "4. Keep all facts, metrics, and numbers exactly as written — do NOT invent "
            "percentages, quantities, or outcomes not present in the source.\n"
            "5. If there are 6 or fewer source bullets, include ALL of them — do not drop any.\n"
            "6. If there are more than 6 source bullets, output at most 6, dropping the least relevant.\n"
            "7. Order bullets by relevance to this specific job — most relevant first.\n"
            "8. Do NOT alter proper nouns: company names, product names, and tool names must "
            "appear exactly as written in the source bullets.\n\n"
            "PROSE NOTE: Lightly rephrase for natural flow where possible — vary sentence openings "
            "so not every bullet starts with the same verb form. Facts, metrics, and proper nouns "
            "must remain unchanged per the rules above.\n\n"
            "Return a JSON object: {\"bullets\": [\"...\", \"...\"]}"
        )
        try:
            bullets_result = llm.complete_structured(
                bullets_prompt, {"bullets": ["string"]}
            )
            # LLM occasionally returns a bare list instead of {"bullets": [...]}
            if isinstance(bullets_result, list):
                new_bullets = bullets_result
            else:
                new_bullets = bullets_result.get("bullets")
            if isinstance(new_bullets, list) and new_bullets:
                # Enforce: if LLM dropped bullets it shouldn't have, restore originals
                if len(bullets) <= 6 and len(new_bullets) < len(bullets):
                    logger.debug(
                        "LLM dropped %d/%d bullets for %s — restoring missing ones",
                        len(bullets) - len(new_bullets), len(bullets), entry.get("company"),
                    )
                    seen = {b.strip().lower() for b in new_bullets}
                    for orig in bullets:
                        if orig.strip().lower() not in seen:
                            new_bullets.append(orig)
                # Python-level sort by JD relevance — more reliable than model ordering
                new_bullets.sort(key=_bullet_relevance, reverse=True)
                entry["bullets"] = new_bullets[:6]
        except Exception as _exc:
            logger.warning(
                "Failed to rewrite bullets for %s, keeping original",
                entry.get("company"),
                exc_info=True,
            )

    result["projects"] = projects

    # Skill selection: prioritise JD matches (using the JD's own casing), then
    # fill remaining slots with profile skills most relevant to the role.
    if result.get("skills"):
        result["skills"] = _select_skills(
            result["skills"],
            f"{job_title} {job.get('description', '')}",
        )

    return result


def _select_skills(skills: list[str], jd_text: str, cap: int = 20) -> list[str]:
    """Return a curated, JD-prioritised skill list for the rendered CV.

    Rules:
    - Skills that appear verbatim in the JD (case-insensitive) are included
      first, in order of their first appearance in the JD, using the JD's
      exact casing so the ATS sees an exact token match.
    - Remaining slots (up to *cap*) are filled with the profile skills that
      share the most word overlap with the JD, preserving profile casing.
    - Multi-word descriptive phrases (3+ words) are excluded from filler —
      they belong in experience bullets, not a skills list.
    - Hard cap of *cap* (default 20) total skills.
    """
    if not skills:
        return []

    def _jd_match(skill: str) -> re.Match | None:
        """Return the first JD match for *skill*, respecting word boundaries."""
        escaped = re.escape(skill)
        pattern = r'(?<![a-zA-Z0-9])' + escaped + r'(?![a-zA-Z0-9])'
        return re.search(pattern, jd_text, re.IGNORECASE)

    seen_lower: set[str] = set()
    jd_matched: list[tuple[int, str]] = []  # (position, jd-cased term)
    unmatched: list[str] = []

    for skill in skills:
        key = skill.lower()
        if key in seen_lower:
            continue
        seen_lower.add(key)
        m = _jd_match(skill)
        if m:
            jd_matched.append((m.start(), m.group(0)))
        else:
            unmatched.append(skill)

    # Sort matched skills by first appearance in JD
    jd_matched.sort(key=lambda x: x[0])
    selected = [term for _, term in jd_matched]

    # Fill remaining slots: score unmatched by word overlap with the JD.
    # Exclude multi-word descriptive phrases (3+ words) — not real skill tokens.
    remaining = cap - len(selected)
    if remaining > 0 and unmatched:
        jd_words = set(re.findall(r'\b\w{4,}\b', jd_text.lower()))

        def _overlap(skill: str) -> int:
            return len(set(re.findall(r'\b\w{4,}\b', skill.lower())) & jd_words)

        filler = [s for s in unmatched if len(s.split()) == 1]
        filler.sort(key=_overlap, reverse=True)
        selected.extend(filler[:remaining])

    return selected[:cap]
