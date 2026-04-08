"""
LLM-powered portfolio enrichment utilities.

extract_tech_stack() — infer a normalised tech stack list from a project
description or README, used as a background task when a portfolio item is
saved with a description but no tech_stack.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.llm.client import LLMClient


def extract_tech_stack_batch(
    items: list[dict],
    llm: "LLMClient",
    max_chars_per_readme: int = 600,
) -> dict[int, list[str]]:
    """Extract tech stacks from multiple portfolio items in a single LLM call.

    Each item dict must have 'id' (int) and 'description' (str).
    Returns {item_id: [tech_names]} for each item that yielded results.
    """
    if not items:
        return {}

    parts: list[str] = []
    for item in items:
        desc = (item.get("description") or "")[:max_chars_per_readme]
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


def extract_tech_stack(description: str, llm: "LLMClient") -> list[str]:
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
