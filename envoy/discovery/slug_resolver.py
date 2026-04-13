"""
LLM-based platform slug resolver — shared pre-processing step for discovery adapters.

Replaces hardcoded static keyword→slug maps with:
  1. A cached list of all known categories/slugs per platform (platform_categories table, TTL 7d)
  2. An LLM selection step that picks the relevant subset for the current candidate profile
  3. A cached LLM selection keyed on (platform, candidate_fit_hash)

The LLM does *selection from a bounded list* — it cannot hallucinate slugs that don't exist
in the platform_categories table.  Any slug returned by the LLM that is not in the known list
is silently dropped before the result is cached.

Fallback behaviour:
  - If LLM is unavailable, _static_fallback() uses the original keyword-match logic against
    the static maps imported from each adapter module.
  - If the DB is unavailable, get_slugs() returns [] (same as the current behaviour when
    profile cannot be loaded).

Usage::

    resolver = SlugResolver("freelancer", db=db, llm=llm)
    slugs = resolver.get_slugs(profile)   # list[str]
    # For Freelancer, convert back to int before querying the API:
    skill_ids = [int(s) for s in slugs]
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from typing import TYPE_CHECKING, Callable

import httpx
from bs4 import BeautifulSoup

if TYPE_CHECKING:
    from envoy.candidate.profile import CandidateProfile
    from envoy.database.tracker import DatabaseTracker
    from envoy.llm.client import GroqClient

logger = logging.getLogger("envoy.discovery.slug_resolver")

_CATEGORY_TTL_DAYS = 7

# Per-platform lock to prevent duplicate concurrent refreshes inside the thread pool.
_refresh_locks: dict[str, threading.Lock] = {}
_refresh_locks_mutex = threading.Lock()


def _get_refresh_lock(platform: str) -> threading.Lock:
    with _refresh_locks_mutex:
        if platform not in _refresh_locks:
            _refresh_locks[platform] = threading.Lock()
        return _refresh_locks[platform]


# ---------------------------------------------------------------------------
# Platform-specific category fetchers
# ---------------------------------------------------------------------------

_HTTP_TIMEOUT = 15.0
_USER_AGENT = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


def _fetch_freelancer_categories() -> list[dict]:
    """Fetch all skill categories from the Freelancer public API.

    Returns list[{slug, label, category}] where slug is the numeric ID as a string.
    The /api/projects/0.1/jobs/ endpoint returns 820+ skills in one unauthenticated call.
    """
    url = "https://www.freelancer.com/api/projects/0.1/jobs/"
    try:
        resp = httpx.get(
            url,
            headers={"User-Agent": _USER_AGENT},
            timeout=_HTTP_TIMEOUT,
            follow_redirects=True,
        )
        resp.raise_for_status()
        data = resp.json()
        result = data.get("result") or []
        categories = []
        for skill in result:
            skill_id = skill.get("id")
            name = skill.get("name", "")
            seo_url = skill.get("seo_url", "")
            cat = (skill.get("category") or {}).get("name", "")
            if skill_id and name:
                categories.append({
                    "slug": str(skill_id),
                    "label": name,
                    "category": cat or None,
                })
        logger.info(
            "Freelancer: fetched %d skill categories",
            len(categories),
            extra={"phase": "discovery", "action": "categories_fetched"},
        )
        return categories
    except Exception as exc:
        logger.warning(
            "Freelancer: failed to fetch categories: %s", exc,
            extra={"phase": "discovery", "action": "categories_fetch_error"},
        )
        return []


def _fetch_twine_categories() -> list[dict]:
    """Return the known Twine role slug taxonomy.

    Twine's collaboration API uses role slugs like "developer", "game-developer",
    "ai-engineer" etc. (accessed via /find/{slug} on the website). The /jobs page
    serves a different section (creative hire listings) whose links don't match the
    API slug format. Since the taxonomy is small (~25 slugs) and stable, we use the
    verified static list rather than an unreliable scrape.
    """
    cats = _twine_static_categories()
    logger.info(
        "Twine: loaded %d role slugs from static taxonomy",
        len(cats),
        extra={"phase": "discovery", "action": "categories_fetched"},
    )
    return cats


def _twine_static_categories() -> list[dict]:
    """Known Twine role slugs as a static fallback (scraped 2026-04)."""
    slugs = [
        ("developer", "Developer", "Technology"),
        ("front-end-developer", "Front-End Developer", "Technology"),
        ("back-end-developer", "Back-End Developer", "Technology"),
        ("web-developer", "Web Developer", "Technology"),
        ("full-stack-developer", "Full-Stack Developer", "Technology"),
        ("ai-engineer", "AI Engineer", "Technology"),
        ("app-developer", "App Developer", "Technology"),
        ("blockchain-developer", "Blockchain Developer", "Technology"),
        ("cloud-developer", "Cloud Developer", "Technology"),
        ("game-developer", "Game Developer", "Technology"),
        ("database-developer", "Database Developer", "Technology"),
        ("devops-developer", "DevOps Developer", "Technology"),
        ("cms-developer", "CMS Developer", "Technology"),
        ("qa-engineer", "QA Engineer", "Technology"),
        ("ecommerce-developer", "eCommerce Developer", "Technology"),
        ("programmer", "Programmer", "Technology"),
        ("mobile-developer", "Mobile Developer", "Technology"),
        ("project-manager", "Project Manager", "Management"),
        ("data-analyst", "Data Analyst", "Data"),
        ("data-scientist", "Data Scientist", "Data"),
        ("product-designer", "Product Designer", "Design"),
        ("ui-designer", "UI Designer", "Design"),
        ("ux-designer", "UX Designer", "Design"),
        ("web-designer", "Web Designer", "Design"),
        ("game-designer", "Game Designer", "Design"),
    ]
    return [{"slug": s, "label": l, "category": c} for s, l, c in slugs]


def _fetch_truelancer_categories() -> list[dict]:
    """Seed Truelancer categories from the known static map (no live API).

    Truelancer has no category enumeration endpoint. The static map values
    are the authoritative slug list. This function converts them into the
    standard {slug, label, category} format.
    """
    # Import here to avoid circular dependency; the map lives in the adapter.
    from envoy.discovery.adapters.truelancer import _SKILL_SLUG_MAP

    seen: set[str] = set()
    categories = []
    for slugs in _SKILL_SLUG_MAP.values():
        for slug in slugs:
            if slug not in seen:
                seen.add(slug)
                label = slug.replace("-", " ").replace(".", " ").title()
                categories.append({"slug": slug, "label": label, "category": None})

    logger.info(
        "Truelancer: seeded %d categories from static map",
        len(categories),
        extra={"phase": "discovery", "action": "categories_fetched"},
    )
    return categories


def _fetch_pph_categories() -> list[dict]:
    """Scrape the full category taxonomy from PeoplePerHour's /freelance-jobs page.

    PPH organises listings by hierarchical category paths like
    "technology-programming/game-development". The browse nav on /freelance-jobs
    contains the full list including categories beyond the hardcoded 5.
    """
    url = "https://www.peopleperhour.com/freelance-jobs"
    try:
        resp = httpx.get(
            url,
            headers={"User-Agent": _USER_AGENT, "Accept-Language": "en-GB,en;q=0.9"},
            timeout=_HTTP_TIMEOUT,
            follow_redirects=True,
        )
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, "html.parser")

        categories = []
        seen: set[str] = set()

        # Category links: /freelance-jobs/{top}/{sub}
        for a in soup.find_all("a", href=True):
            href: str = a["href"]
            if href.startswith("/freelance-jobs/"):
                path = href[len("/freelance-jobs/"):].strip("/").split("?")[0]
                # We want two-level paths only (top/sub), not bare top-level
                parts = path.split("/")
                if len(parts) == 2 and path not in seen:
                    seen.add(path)
                    label = a.get_text(strip=True) or parts[1].replace("-", " ").title()
                    top_cat = parts[0].replace("-", " ").title()
                    categories.append({"slug": path, "label": label, "category": top_cat})

        if not categories:
            logger.warning(
                "PPH: no category paths found — falling back to static list",
                extra={"phase": "discovery", "action": "categories_empty"},
            )
            return _pph_static_categories()

        logger.info(
            "PPH: scraped %d category paths from /freelance-jobs",
            len(categories),
            extra={"phase": "discovery", "action": "categories_fetched"},
        )
        return categories
    except Exception as exc:
        logger.warning(
            "PPH: failed to scrape categories: %s — using static list", exc,
            extra={"phase": "discovery", "action": "categories_fetch_error"},
        )
        return _pph_static_categories()


def _pph_static_categories() -> list[dict]:
    """Known PPH category paths as a static fallback."""
    entries = [
        ("technology-programming/programming-coding", "Programming & Coding", "Technology & Programming"),
        ("technology-programming/data-science-analysis", "Data Science & Analysis", "Technology & Programming"),
        ("technology-programming/website-development", "Website Development", "Technology & Programming"),
        ("technology-programming/databases", "Databases", "Technology & Programming"),
        ("technology-programming/mobile-app-development", "Mobile App Development", "Technology & Programming"),
        ("technology-programming/game-development", "Game Development", "Technology & Programming"),
        ("technology-programming/ai-machine-learning", "AI & Machine Learning", "Technology & Programming"),
        ("technology-programming/devops-cloud", "DevOps & Cloud", "Technology & Programming"),
    ]
    return [{"slug": s, "label": l, "category": c} for s, l, c in entries]


# Registry: platform name → fetcher function
_FETCHERS: dict[str, Callable[[], list[dict]]] = {
    "freelancer": _fetch_freelancer_categories,
    "twine": _fetch_twine_categories,
    "truelancer": _fetch_truelancer_categories,
    "peopleperhour": _fetch_pph_categories,
}

# Static fallback maps — used by _static_fallback() when LLM unavailable.
# These are the original keyword→slug dicts from each adapter.
def _static_fallback_freelancer(roles: list[str]) -> list[str]:
    from envoy.discovery.adapters.freelancer import _SKILL_KEYWORD_MAP
    ids: set[int] = set()
    for role in roles:
        lower = role.lower()
        for kw, kw_ids in _SKILL_KEYWORD_MAP.items():
            if kw in lower:
                ids.update(kw_ids)
    return [str(i) for i in ids]


def _static_fallback_twine(roles: list[str]) -> list[str]:
    from envoy.discovery.adapters.twine import _ROLE_SLUG_MAP
    seen: set[str] = set()
    slugs: list[str] = []
    for role in roles:
        lower = role.lower()
        for kw, kw_slugs in _ROLE_SLUG_MAP.items():
            if kw in lower:
                for s in kw_slugs:
                    if s not in seen:
                        seen.add(s)
                        slugs.append(s)
    return slugs


def _static_fallback_truelancer(roles: list[str]) -> list[str]:
    from envoy.discovery.adapters.truelancer import _SKILL_SLUG_MAP
    seen: set[str] = set()
    slugs: list[str] = []
    for role in roles:
        lower = role.lower()
        for kw, kw_slugs in _SKILL_SLUG_MAP.items():
            if kw in lower:
                for s in kw_slugs:
                    if s not in seen:
                        seen.add(s)
                        slugs.append(s)
        # Fallback: normalise unmapped roles directly to slugs
        normalised = lower.strip().replace(" ", "-")
        if normalised and normalised not in seen:
            seen.add(normalised)
            slugs.append(normalised)
    return slugs


def _static_fallback_pph(_roles: list[str]) -> list[str]:
    from envoy.discovery.adapters.peopleperhour import _TECH_CATEGORIES
    return list(_TECH_CATEGORIES)


_STATIC_FALLBACKS: dict[str, Callable[[list[str]], list[str]]] = {
    "freelancer": _static_fallback_freelancer,
    "twine": _static_fallback_twine,
    "truelancer": _static_fallback_truelancer,
    "peopleperhour": _static_fallback_pph,
}

# Maximum categories to include in the LLM prompt (keeps context manageable).
# Freelancer has 3000+ skills — pre-filter reduces to this many before the LLM call.
# Tested: 150 causes empty responses from qwen2.5:7b; 50 works reliably.
_MAX_CATEGORIES_IN_PROMPT = 50
_MAX_SLUGS_RETURNED = 20


# ---------------------------------------------------------------------------
# SlugResolver
# ---------------------------------------------------------------------------

class SlugResolver:
    """Resolve platform search slugs for a candidate profile via LLM selection.

    The resolver caches two things in SQLite:
    - platform_categories: the full slug universe for a platform (TTL 7 days)
    - platform_slug_selections: the LLM's selection for a given profile hash

    If the LLM is unavailable, falls back to keyword-matching against the
    original static maps.
    """

    def __init__(
        self,
        platform: str,
        db: "DatabaseTracker",
        llm: "GroqClient | None" = None,
        category_ttl_days: int = _CATEGORY_TTL_DAYS,
    ) -> None:
        self._platform = platform
        self._db = db
        self._llm = llm
        self._ttl_days = category_ttl_days

    def get_slugs(self, profile: "CandidateProfile") -> list[str]:
        """Return platform slugs relevant to the candidate profile.

        Resolution order:
          1. platform_slug_selections cache hit → return immediately
          2. Ensure platform_categories is fresh
          3. LLM available → _select_via_llm() → cache → return
          4. LLM unavailable → _static_fallback() → return (not cached)
        """
        from envoy.scoring.llm_fit import candidate_fit_hash

        candidate_hash = candidate_fit_hash(profile)

        # 1. Cache hit
        cached = self._db.get_slug_selection(self._platform, candidate_hash)
        if cached is not None:
            logger.debug(
                "%s: slug selection cache hit (%d slugs)",
                self._platform, len(cached),
                extra={"phase": "discovery", "action": "slug_cache_hit"},
            )
            return cached

        # 2. Ensure categories are fresh
        categories = self._ensure_categories()

        if not categories:
            logger.warning(
                "%s: no categories available — falling back to static map",
                self._platform,
                extra={"phase": "discovery", "action": "slug_no_categories"},
            )
            return self._static_fallback(profile)

        # 3. LLM selection
        if self._llm is not None:
            selected = self._select_via_llm(profile, categories)
            if selected:
                self._db.save_slug_selection(self._platform, candidate_hash, selected)
                logger.info(
                    "%s: LLM selected %d/%d slugs, cached for profile hash %s",
                    self._platform, len(selected), len(categories), candidate_hash,
                    extra={"phase": "discovery", "action": "slug_llm_selected"},
                )
                return selected
            logger.warning(
                "%s: LLM returned no slugs — falling back to static map",
                self._platform,
                extra={"phase": "discovery", "action": "slug_llm_empty"},
            )

        # 4. Static fallback
        return self._static_fallback(profile)

    def refresh_categories(self) -> int:
        """Force-refresh platform categories, replacing all rows atomically."""
        lock = _get_refresh_lock(self._platform)
        with lock:
            fetcher = _FETCHERS.get(self._platform)
            if fetcher is None:
                logger.warning(
                    "%s: no category fetcher registered", self._platform,
                    extra={"phase": "discovery", "action": "no_fetcher"},
                )
                return 0
            categories = fetcher()
            if categories:
                self._db.save_platform_categories(self._platform, categories)
            return len(categories)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _ensure_categories(self) -> list[dict]:
        """Return cached categories, refreshing if stale or empty."""
        cats = self._db.get_platform_categories(self._platform)
        if cats and not self._is_stale(cats):
            return cats
        # Refresh (lock prevents duplicate concurrent fetches)
        lock = _get_refresh_lock(self._platform)
        if lock.acquire(blocking=False):
            try:
                fetcher = _FETCHERS.get(self._platform)
                if fetcher:
                    fresh = fetcher()
                    if fresh:
                        self._db.save_platform_categories(self._platform, fresh)
                        return fresh
            finally:
                lock.release()
        else:
            # Another thread is refreshing — use stale cache rather than blocking
            logger.debug(
                "%s: categories refresh in progress — using stale cache",
                self._platform,
                extra={"phase": "discovery", "action": "slug_stale_cache_used"},
            )
        return cats

    def _is_stale(self, categories: list[dict]) -> bool:
        """Return True if the oldest fetched_at exceeds TTL."""
        if not categories:
            return True
        import datetime as _dt
        oldest = min(c["fetched_at"] for c in categories)
        try:
            fetched = _dt.datetime.fromisoformat(oldest.replace("Z", "+00:00"))
            age = _dt.datetime.now(_dt.timezone.utc) - fetched.replace(
                tzinfo=fetched.tzinfo or _dt.timezone.utc
            )
            return age.days >= self._ttl_days
        except (ValueError, AttributeError):
            return True

    def _select_via_llm(
        self, profile: "CandidateProfile", categories: list[dict]
    ) -> list[str]:
        """Ask the LLM to select relevant slugs from the categories list."""
        # For large catalogs (Freelancer: 820+), pre-filter to ~150 by keyword overlap
        if len(categories) > _MAX_CATEGORIES_IN_PROMPT:
            categories = self._pre_filter(categories, profile)

        known_slugs = {c["slug"] for c in categories}

        lines = "\n".join(
            f'- slug: "{c["slug"]}"  label: "{c["label"]}"'
            + (f'  category: "{c["category"]}"' if c.get("category") else "")
            for c in categories
        )

        roles_str = ", ".join(profile.roles[:20]) if profile.roles else "not specified"
        skills_str = ", ".join((profile.skills or [])[:20]) or "not specified"
        desc_str = (getattr(profile, "role_description", None) or "")[:300]

        prompt = f"""You are helping match a job candidate to the correct search categories on a freelance platform.

CANDIDATE PROFILE:
- Target roles: {roles_str}
- Skills: {skills_str}
- Description: {desc_str}

AVAILABLE CATEGORIES ON {self._platform.upper()}:
{lines}

TASK:
Select ALL categories from the list above that a recruiter or client would use to post work
relevant to this candidate. Include adjacent and related categories — it is better to be
inclusive than to miss relevant work. Return ONLY slugs that appear exactly in the list above.
Select between 1 and {_MAX_SLUGS_RETURNED} categories. If nothing is relevant, return an empty list."""

        schema = {
            "type": "object",
            "properties": {
                "selected_slugs": {
                    "type": "array",
                    "items": {"type": "string"},
                }
            },
            "required": ["selected_slugs"],
        }

        try:
            result = self._llm.complete_structured(prompt=prompt, schema=schema)
            raw_slugs: list[str] = result.get("selected_slugs") or []
            # Validate: only return slugs that actually exist in the platform catalog
            valid = [s for s in raw_slugs if s in known_slugs]
            return valid
        except Exception as exc:
            logger.warning(
                "%s: LLM slug selection failed: %s", self._platform, exc,
                extra={"phase": "discovery", "action": "slug_llm_error"},
            )
            return []

    def _pre_filter(
        self, categories: list[dict], profile: "CandidateProfile"
    ) -> list[dict]:
        """Keyword pre-filter for large catalogs — reduces to top ~150 by relevance."""
        keywords = set()
        for term in (profile.roles or []) + (profile.skills or []):
            for word in term.lower().split():
                if len(word) > 2:
                    keywords.add(word)

        def score(cat: dict) -> int:
            text = (cat["label"] + " " + (cat.get("category") or "")).lower()
            return sum(1 for kw in keywords if kw in text)

        scored = sorted(categories, key=score, reverse=True)
        return scored[:_MAX_CATEGORIES_IN_PROMPT]

    def _static_fallback(self, profile: "CandidateProfile") -> list[str]:
        """Keyword-match using the original static maps."""
        fallback_fn = _STATIC_FALLBACKS.get(self._platform)
        if fallback_fn is None:
            return []
        slugs = fallback_fn(profile.roles or [])
        logger.debug(
            "%s: static fallback returned %d slugs",
            self._platform, len(slugs),
            extra={"phase": "discovery", "action": "slug_static_fallback"},
        )
        return slugs
