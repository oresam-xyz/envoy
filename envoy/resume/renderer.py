"""
PDF renderer for tailored resumes — Phase 4a.1

render_pdf(structured, photo_path=None) -> bytes

Uses weasyprint + Jinja2. The weasyprint import is deferred inside the function
body so the module can be imported safely in environments where weasyprint is
not installed (e.g. CI).

Raises RuntimeError on render failure.
"""

from __future__ import annotations

import base64
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger("envoy.resume.renderer")

_TEMPLATE_DIR = Path(__file__).parent
_TEMPLATE_NAME = "template.html"

_MIME_MAP = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png", "gif": "gif", "webp": "webp"}


def render_pdf(structured: dict[str, Any], photo_path: str | None = None) -> bytes:
    """Render structured resume data to a PDF and return raw bytes.

    structured must follow the schema from extractor.py, plus an optional
    'projects' key (list of {year, name, url, description} dicts).

    photo_path: absolute path to a JPEG/PNG headshot. Embedded as a base64
    data URI so weasyprint never makes external filesystem requests.

    Raises RuntimeError on any render failure.
    """
    try:
        from jinja2 import Environment, FileSystemLoader, select_autoescape
        import weasyprint  # noqa: F401 — deferred; not used at module import time
    except ImportError as exc:
        raise RuntimeError(
            "weasyprint and jinja2 are required for PDF rendering. "
            "Install with: pip install 'envoy[dashboard]'"
        ) from exc

    # Encode photo as base64 data URI
    photo_data_uri: str | None = None
    if photo_path:
        try:
            photo_bytes = Path(photo_path).read_bytes()
            b64 = base64.b64encode(photo_bytes).decode("ascii")
            ext = Path(photo_path).suffix.lower().lstrip(".")
            mime = _MIME_MAP.get(ext, "jpeg")
            photo_data_uri = f"data:image/{mime};base64,{b64}"
        except Exception:
            logger.warning("Failed to load photo from %s", photo_path, exc_info=True)

    render_data = dict(structured)

    # Deduplicate skills case-insensitively, preserving the cased version of
    # the first occurrence (e.g. "Python" wins over a later "python").
    if render_data.get("skills"):
        seen: set[str] = set()
        deduped: list[str] = []
        for s in render_data["skills"]:
            key = s.lower()
            if key not in seen:
                seen.add(key)
                deduped.append(s)
        render_data["skills"] = deduped

    # Sort education newest-first by year.
    if render_data.get("education"):
        def _edu_year(entry: dict) -> int:
            raw = str(entry.get("year") or "")
            # Extract the last 4-digit year found (handles "2019–2021" → 2021)
            import re as _re
            years = _re.findall(r"\d{4}", raw)
            return int(years[-1]) if years else 0
        render_data["education"] = sorted(render_data["education"], key=_edu_year, reverse=True)

    env = Environment(
        loader=FileSystemLoader(str(_TEMPLATE_DIR)),
        autoescape=select_autoescape(["html"]),
    )
    template = env.get_template(_TEMPLATE_NAME)
    html_str = template.render(r=render_data, photo=photo_data_uri)

    try:
        import weasyprint as _wp
        pdf_bytes: bytes = _wp.HTML(string=html_str).write_pdf()
    except Exception as exc:
        raise RuntimeError(f"weasyprint render failed: {exc}") from exc

    return pdf_bytes
