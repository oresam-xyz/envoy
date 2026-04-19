"""
LLM client — Claude CLI backend.

Wraps `claude -p` as a subprocess so the existing Claude Code subscription
is reused for all automated pipeline LLM calls (scoring, email classification,
CV tailoring, answer generation, cover letters).

All clients expose:
  complete(prompt, system, temperature) -> str
  complete_structured(prompt, schema, temperature) -> dict

No global state — always inject via constructor or build_llm_client().

Subprocess overhead: each call spawns a fresh `claude` process (~1–2s).
The SQLite caches (llm_score_cache, location_compat_cache) absorb most
repeated scoring calls, so the overhead is only paid on genuinely new work.
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import os
import subprocess
import time
from datetime import datetime, timezone, timedelta

import tiktoken as _tiktoken

_TOKENISER = _tiktoken.get_encoding("cl100k_base")


def truncate_to_tokens(text: str, max_tokens: int = 10_000) -> str:
    """Cap text to max_tokens (cl100k_base). No-op for normal JDs; guards against pathological inputs."""
    tokens = _TOKENISER.encode(text)
    if len(tokens) <= max_tokens:
        return text
    return _TOKENISER.decode(tokens[:max_tokens])

logger = logging.getLogger("envoy.llm.client")

# ---------------------------------------------------------------------------
# Context helpers
# ---------------------------------------------------------------------------

# SAST = UTC+2 (no DST)
_SAST = timezone(timedelta(hours=2))


def _in_interactive_session() -> bool:
    """True when running inside a Claude Code agent session.

    Claude Code sets CLAUDE_CODE_ENTRYPOINT in its process environment.
    Systemd services and cron jobs will not have this variable.
    """
    return bool(os.environ.get("CLAUDE_CODE_ENTRYPOINT"))


def _in_business_hours(
    start: int = 8,
    end: int = 18,
    weekdays_only: bool = True,
) -> bool:
    """True when the current SAST time falls within the suppression window.

    Args:
        start: window start hour, inclusive (default 8 → 08:00 SAST)
        end: window end hour, exclusive (default 18 → 18:00 SAST)
        weekdays_only: if True, weekends (Sat/Sun) are never suppressed
    """
    now = datetime.now(_SAST)
    if weekdays_only and now.weekday() >= 5:  # 5=Sat, 6=Sun
        return False
    return start <= now.hour < end

# ---------------------------------------------------------------------------
# Claude CLI backend
# ---------------------------------------------------------------------------

_CLAUDE_MODEL = "claude-haiku-4-5-20251001"
_CLAUDE_TIMEOUT = 120.0
# Shorter retry delays than Groq — failures here are transient CLI errors,
# not API rate limits (Claude Code handles throttling internally).
_CLAUDE_RETRY_DELAYS = (2.0, 5.0, 10.0)


class ClaudeCliClient:
    """LLM client that delegates to `claude -p` subprocess.

    Uses the active Claude Code session so no separate API key or billing
    is required. Each call spawns a fresh process; the existing SQLite
    caches in the pipeline mean most scoring calls are cache hits.

    Call frequency by site:
      - llm_fit scoring:    1 per new job    (cached permanently after first run)
      - location compat:    1 per location   (cached permanently after first run)
      - email classifier:   1 per ambiguous email (~1.5s overhead acceptable)
      - answer generation:  1–5 per application
      - cover letter:       1–2 per application
      - CV tailoring:       5–13 per application (heaviest consumer)
    """

    is_local: bool = True

    def __init__(self, model: str = _CLAUDE_MODEL, timeout: float = _CLAUDE_TIMEOUT) -> None:
        self._model = model
        self._timeout = timeout
        self._session_calls = 0

    def _call(self, prompt: str) -> str:
        """Run `claude -p <prompt>` and return the text result."""
        cmd = [
            "claude",
            "-p", prompt,
            "--output-format", "json",
            "--max-turns", "1",
            "--model", self._model,
        ]

        last_exc: Exception | None = None
        for attempt, delay in enumerate((*_CLAUDE_RETRY_DELAYS, None), start=1):
            try:
                result = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=self._timeout,
                )
                if result.returncode != 0:
                    raise RuntimeError(
                        f"claude exited {result.returncode}: {result.stderr[:200]}"
                    )
                body = json.loads(result.stdout)
                self._session_calls += 1
                # claude --output-format json wraps the response in {"result": "..."}
                return body.get("result") or body.get("content") or str(body)
            except Exception as exc:
                last_exc = exc
                if delay is None:
                    break
                logger.debug(
                    "ClaudeCliClient attempt %d failed (%s), retrying in %.0fs",
                    attempt, exc, delay,
                )
                time.sleep(delay)

        raise RuntimeError(
            f"claude -p failed after {len(_CLAUDE_RETRY_DELAYS) + 1} attempts"
        ) from last_exc

    @property
    def session_usage(self) -> dict:
        """Token usage is not available from the CLI; returns call count only."""
        return {
            "model": self._model,
            "input_tokens": 0,
            "output_tokens": 0,
            "calls": self._session_calls,
        }

    def complete(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float | None = None,
    ) -> str:
        """Return a plain-text completion."""
        full_prompt = f"{system}\n\n{prompt}" if system else prompt
        return self._call(full_prompt)

    def complete_structured(
        self,
        prompt: str,
        schema: dict,
        temperature: float = 0.0,
    ) -> dict:
        """Return a dict matching schema by embedding the schema in the prompt."""
        system = (
            "You are a structured-output assistant. "
            "Respond ONLY with valid JSON matching this schema:\n"
            + json.dumps(schema, indent=2)
            + "\nDo not include any text outside the JSON object."
        )
        raw = self._call(f"{system}\n\n{prompt}")

        # Strip markdown code fences if the model wrapped the JSON anyway
        raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
        raw = re.sub(r"\s*```$", "", raw)

        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                return json.loads(match.group())
            raise ValueError(f"Claude CLI returned non-JSON: {raw[:200]!r}")

    def close(self) -> None:
        """No-op — kept for interface compatibility with context manager usage."""

    def __enter__(self) -> "ClaudeCliClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


# Alias — all other modules import this name so swapping the backend
# only requires changing this one file.
LLMClient = ClaudeCliClient


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def build_llm_client(credentials_store=None, db=None) -> "ClaudeCliClient | None":
    """Build a ClaudeCliClient for unattended automation, or None to suppress LLM.

    Returns None (LLM disabled) when ANY of the following are true:
    1. Running inside a Claude Code interactive session
       (CLAUDE_CODE_ENTRYPOINT env var is set) — Claude handles intelligent
       steps via MCP tools; automated calls would be redundant.
    2. Business hours suppression is enabled and the current SAST time falls
       within the configured window (default 08:00–18:00, weekdays only).
       Configurable via llm.business_hours_* settings in the DB.
    3. ``claude`` binary not found on PATH.

    Outside business hours, in an unattended process (systemd/cron), with the
    binary available → returns a ClaudeCliClient.

    Whether to use the LLM for a given task (e.g. scoring vs outreach) is the
    caller's responsibility — the factory does not inspect pipeline mode flags.
    """
    # ── 1. Interactive Claude Code session ───────────────────────────────────
    if _in_interactive_session():
        logger.info(
            "LLM: interactive Claude Code session detected (CLAUDE_CODE_ENTRYPOINT=%s) — "
            "automated LLM disabled; use MCP tools to grade and apply",
            os.environ.get("CLAUDE_CODE_ENTRYPOINT"),
            extra={"phase": "llm", "action": "client_init", "backend": "none", "reason": "interactive_session"},
        )
        return None

    # ── 2. Business hours guard ───────────────────────────────────────────────
    # Read configurable bounds from DB settings; fall back to hardcoded defaults.
    bh_suppress      = True
    bh_start         = 8
    bh_end           = 18
    bh_weekdays_only = True
    if db is not None:
        flat = db.get_settings()
        bh_suppress      = flat.get("llm.business_hours_suppress",      bh_suppress)
        bh_start         = int(flat.get("llm.business_hours_start",     bh_start))
        bh_end           = int(flat.get("llm.business_hours_end",       bh_end))
        bh_weekdays_only = flat.get("llm.business_hours_weekdays_only", bh_weekdays_only)

    if bh_suppress and _in_business_hours(bh_start, bh_end, bh_weekdays_only):
        now = datetime.now(_SAST)
        logger.info(
            "LLM: business hours (%s SAST) — automated LLM suppressed until %02d:00",
            now.strftime("%H:%M"),
            bh_end,
            extra={"phase": "llm", "action": "client_init", "backend": "none", "reason": "business_hours"},
        )
        return None

    # ── 3. Binary check ──────────────────────────────────────────────────────
    if shutil.which("claude") is not None:
        logger.info(
            "LLM: unattended mode — using Claude CLI (%s)",
            _CLAUDE_MODEL,
            extra={"phase": "llm", "action": "client_init", "backend": "claude_cli", "model": _CLAUDE_MODEL},
        )
        return ClaudeCliClient()

    logger.warning(
        "LLM: `claude` binary not found on PATH — LLM features disabled. "
        "Install Claude Code to enable automated scoring and application building.",
        extra={"phase": "llm", "action": "client_init", "backend": "none"},
    )
    return None


def build_scoring_client(db=None) -> "ClaudeCliClient | None":
    """Build a ClaudeCliClient for explicit scoring calls.

    Same as build_llm_client() but skips the interactive-session guard —
    when scoring is explicitly triggered (MCP run_scoring, FE orchestrator)
    the caller wants the ClaudeCliClient regardless of whether a Claude Code
    session is active.  Business hours suppression still applies.
    """
    bh_suppress      = True
    bh_start         = 8
    bh_end           = 18
    bh_weekdays_only = True
    if db is not None:
        flat = db.get_settings()
        bh_suppress      = flat.get("llm.business_hours_suppress",      bh_suppress)
        bh_start         = int(flat.get("llm.business_hours_start",     bh_start))
        bh_end           = int(flat.get("llm.business_hours_end",       bh_end))
        bh_weekdays_only = flat.get("llm.business_hours_weekdays_only", bh_weekdays_only)

    if bh_suppress and _in_business_hours(bh_start, bh_end, bh_weekdays_only):
        now = datetime.now(_SAST)
        logger.info(
            "LLM scoring: business hours (%s SAST) — suppressed until %02d:00",
            now.strftime("%H:%M"), bh_end,
            extra={"phase": "llm", "action": "client_init", "backend": "none", "reason": "business_hours"},
        )
        return None

    if shutil.which("claude") is not None:
        logger.info(
            "LLM scoring: using Claude CLI (%s)",
            _CLAUDE_MODEL,
            extra={"phase": "llm", "action": "client_init", "backend": "claude_cli", "model": _CLAUDE_MODEL},
        )
        return ClaudeCliClient()

    logger.warning(
        "LLM scoring: `claude` binary not found — scoring disabled.",
        extra={"phase": "llm", "action": "client_init", "backend": "none"},
    )
    return None
