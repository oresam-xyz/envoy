"""
LLM-powered portfolio enrichment utilities.

extract_tech_stack_batch() — infer a normalised tech stack list from a project
README, used as a background task when a portfolio item is saved with a readme
but no tech_stack.

generate_description_batch() — generate a plain-text CV description (1-2 sentences)
for each item that lacks one, using the readme as source. Loops per item until
confidence >= 0.80 or 3 attempts are exhausted.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.llm.client import GroqClient

logger = logging.getLogger("envoy.portfolio.enrichment")


def extract_tech_stack_batch(
    items: list[dict],
    llm: "GroqClient",
    max_chars_per_readme: int = 600,
) -> dict[int, list[str]]:
    """Extract tech stacks from multiple portfolio items in a single LLM call.

    Each item dict must have 'id' (int) and 'readme' (str, full README content).
    Falls back to 'description' if 'readme' is absent.
    Returns {item_id: [tech_names]} for each item that yielded results.
    """
    if not items:
        return {}

    parts: list[str] = []
    for item in items:
        # Prefer readme (full content) for tech extraction; fall back to description.
        source = item.get("readme") or item.get("description") or ""
        desc = source[:max_chars_per_readme]
        if not desc.strip():
            continue
        parts.append(f"PROJECT {item['id']} ({item.get('title', 'Untitled')}):\n{desc}")

    if not parts:
        return {}

    schema = {"results": [{"id": 0, "tech_stack": ["string"]}]}
    prompt = (
        "For each project below, extract the programming languages, frameworks, libraries, "
        "databases, cloud services, and developer tools mentioned. Return a JSON object with "
        '"results" — a list of objects each with "id" (integer matching the PROJECT id) and '
        '"tech_stack" (list of short canonical names).\n\n'
        "Rules:\n"
        "- Each item must be EXACTLY 1-2 words — a single technology name.\n"
        '- Strip ALL version numbers and qualifiers: "React" not "React 19", '
        '"Spring Boot" not "Spring Boot 3.x", "Java" not "Java 21", '
        '"PostgreSQL" not "PostgreSQL 15+", "Redis" not "Redis 7+".\n'
        "- No parenthetical descriptions — never include parentheses.\n"
        "- Only include widely recognised technologies that would appear on a CV.\n"
        '- Exclude: "REST", "API", "Git", "SSH", "CLI", "LLM", "JSON", "web", game titles, '
        "project-specific names.\n"
        "- At most 10 items per project.\n\n"
        + "\n\n---\n\n".join(parts)
    )

    try:
        result = llm.complete_structured(prompt, schema)
        entries = result.get("results") or []
        out: dict[int, list[str]] = {}
        for entry in entries:
            if not isinstance(entry, dict) or "id" not in entry:
                continue
            techs = []
            for t in entry.get("tech_stack") or []:
                t = str(t).strip()
                if not t or "(" in t or len(t) > 30:
                    continue
                if t.lower() in _BLOCKLIST:
                    continue
                techs.append(t)
            if techs:
                out[entry["id"]] = techs
        return out
    except Exception:
        return {}


# Terms the LLM frequently emits that aren't useful CV skills.
_BLOCKLIST = frozenset(s.lower() for s in [
    "REST", "API", "Git", "SSH", "CLI", "LLM", "JSON", "web", "HTTP", "HTTPS",
    "stdio", "stdlib", "bash", "systemd", "cron", "Linux", "Windows", "macOS",
    "Markdown", "YAML", "TOML", "XML", "CSV", "PDF", "HTML", "CSS",
    "self-attention", "multi-head", "transformer", "BPE tokenization",
    "sharded data pipeline", "Flash Attention",
    "Minecraft", "Paper", "Mineflayer", "Discord",
    "DuckDuckGo", "MullvadVPN", "Mullvad", "ws", "JSON-RPC",
    "OpenAI-compatible API", "Open-Meteo API",
    "Pi", "Perlin Noise", "Mineflayer Bots", "Mineflayer",
])


_DESCRIPTION_SCHEMA = {"description": "string", "confidence": 0.0}

_DESCRIPTION_PROMPT = """\
You are writing project descriptions for a software developer's CV.

Given the project name and README excerpt below, write a 1-2 sentence plain-text \
description suitable for a CV. Requirements:
- No markdown: no #, *, **, `, backticks, hyphens as bullets, or any other markdown syntax
- No headers, no bullet lists — only flowing prose
- State what the project does and the primary technology or domain
- Professional tone; concise (40-180 characters ideal)
- If the README is mostly setup instructions or boilerplate, focus on the purpose \
described at the top

Also rate your confidence that this description meets all requirements (0.0 to 1.0). \
Be critical: penalise yourself if any markdown leaked in, the description is vague, \
or it reads like a README heading rather than a CV description.

Return JSON only: {{"description": "...", "confidence": 0.0}}

PROJECT: {name}
README:
{readme}
"""

_DESCRIPTION_RETRY_PROMPT = """\
Your previous description had issues: {feedback}

Try again. Write a 1-2 sentence plain-text CV description for the project below.
No markdown whatsoever — plain prose only.
Return JSON only: {{"description": "...", "confidence": 0.0}}

PROJECT: {name}
README:
{readme}
"""

_CONFIDENCE_THRESHOLD = 0.80
_MAX_ATTEMPTS = 3


def _grade_description(description: str) -> tuple[bool, str]:
    """Quick deterministic pre-check before storing. Returns (ok, feedback)."""
    issues = []
    for char in ("#", "**", "*", "`", "##"):
        if char in description:
            issues.append(f"contains markdown char {char!r}")
    if len(description) < 30:
        issues.append("too short")
    if len(description) > 300:
        issues.append("too long")
    return (not issues), "; ".join(issues)


def generate_description_batch(
    items: list[dict],
    llm: "GroqClient",
    max_chars_per_readme: int = 1500,
) -> dict[int, str]:
    """Generate plain-text CV descriptions for portfolio items that lack one.

    Each item dict must have 'id' (int), 'title' (str), and 'readme' (str, README content).
    Items with a non-empty 'description' field are skipped.

    Loops per item until LLM confidence >= 0.80 or 3 attempts exhausted.
    Returns {item_id: description_text} for items that produced a usable result.
    """
    out: dict[int, str] = {}

    for item in items:
        item_id = item.get("id")
        if not item_id:
            continue
        if (item.get("description") or "").strip():
            continue  # already has one
        readme = (item.get("readme") or "").strip()[:max_chars_per_readme]
        if not readme:
            continue

        name = item.get("title") or "Untitled"
        best: str | None = None
        best_conf: float = 0.0
        feedback = ""

        for attempt in range(_MAX_ATTEMPTS):
            if attempt == 0:
                prompt = _DESCRIPTION_PROMPT.format(name=name, readme=readme)
            else:
                prompt = _DESCRIPTION_RETRY_PROMPT.format(
                    name=name, readme=readme, feedback=feedback
                )

            try:
                raw = llm.complete_structured(prompt, _DESCRIPTION_SCHEMA)
            except Exception:
                logger.debug("LLM call failed for item %d attempt %d", item_id, attempt + 1)
                break

            description = (raw.get("description") or "").strip()
            conf = float(raw.get("confidence") or 0.0)

            ok, det_issues = _grade_description(description)
            if not ok:
                # Deterministic failure overrides LLM confidence
                conf = min(conf, 0.5)
                feedback = det_issues
                logger.debug(
                    "Item %d attempt %d: deterministic check failed (%s)",
                    item_id, attempt + 1, det_issues,
                )
            else:
                feedback = f"confidence only {conf:.2f} — be more specific or precise"

            if description and conf > best_conf:
                best = description
                best_conf = conf

            logger.debug(
                "Item %d attempt %d: conf=%.2f description=%r",
                item_id, attempt + 1, conf, description[:80],
            )

            if ok and conf >= _CONFIDENCE_THRESHOLD:
                break

        if best:
            out[item_id] = best
            if best_conf < _CONFIDENCE_THRESHOLD:
                logger.warning(
                    "Item %d: stored description with best conf=%.2f (below threshold) after %d attempts",
                    item_id, best_conf, _MAX_ATTEMPTS,
                )

    return out


# Keep old name as alias so any direct callers continue to work during transition.
generate_summary_batch = generate_description_batch


def extract_tech_stack(description: str, llm: "GroqClient") -> list[str]:
    """Ask the LLM to extract a normalised tech stack list from a project description/README.

    Returns a list of short canonical names (e.g. ["Python", "FastAPI", "PostgreSQL"]).
    Returns an empty list if the LLM call fails or returns nothing useful.
    """
    schema = {"tech_stack": ["string"]}
    prompt = (
        "Extract the programming languages, frameworks, libraries, and tools mentioned in "
        "the following project description. Return only a JSON object with a \"tech_stack\" "
        "key containing a list of short, canonical names (e.g. \"Python\", \"FastAPI\", \"PostgreSQL\"). "
        "Exclude generic terms like \"REST\", \"API\", \"Git\". Return at most 10 items.\n\n"
        f"DESCRIPTION:\n{description[:3000]}"
    )
    try:
        result = llm.complete_structured(prompt, schema)
        tech = result.get("tech_stack") or []
        return [str(t) for t in tech if t]
    except Exception:
        return []
