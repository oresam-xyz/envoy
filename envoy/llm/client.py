"""
LLM client — Ollama backend.

All clients expose:
  complete(prompt, system, temperature) -> str
  complete_structured(prompt, schema, temperature) -> dict

No global state — always inject via constructor or build_llm_client().

Business-hours suppression applies to all backends and is configured via
llm.business_hours_* settings in the DB.
"""

from __future__ import annotations

import json
import logging
import re
import subprocess
import time
from datetime import datetime, timezone, timedelta

import httpx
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
# Business-hours helpers
# ---------------------------------------------------------------------------

# SAST = UTC+2 (no DST)
_SAST = timezone(timedelta(hours=2))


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


def _load_bh_settings(db=None) -> tuple[bool, int, int, bool]:
    """Read business-hours settings from DB, opening a connection if needed."""
    bh_suppress      = True
    bh_start         = 8
    bh_end           = 18
    bh_weekdays_only = True
    _close = False
    if db is None:
        try:
            from envoy.database.tracker import DatabaseTracker
            db = DatabaseTracker()
            _close = True
        except Exception:
            return bh_suppress, bh_start, bh_end, bh_weekdays_only
    try:
        flat = db.get_settings()
        bh_suppress      = flat.get("llm.business_hours_suppress",      bh_suppress)
        bh_start         = int(flat.get("llm.business_hours_start",     bh_start))
        bh_end           = int(flat.get("llm.business_hours_end",       bh_end))
        bh_weekdays_only = flat.get("llm.business_hours_weekdays_only", bh_weekdays_only)
    finally:
        if _close:
            try:
                db.close()
            except Exception:
                pass
    return bh_suppress, bh_start, bh_end, bh_weekdays_only


# ---------------------------------------------------------------------------
# Ollama backend
# ---------------------------------------------------------------------------

_OLLAMA_BASE_URL = "http://localhost:11434"
_OLLAMA_MODEL_FALLBACK = "deepseek-r1:14b"
_OLLAMA_TIMEOUT = 180.0
_OLLAMA_RETRY_DELAYS = (2.0, 5.0, 10.0)

# Families whose models expose chain-of-thought via the `think` field
_REASONING_FAMILIES = frozenset({"deepseek-r1", "deepseek-r2", "qwq", "qwq-32b"})


def _ollama_available(base_url: str = _OLLAMA_BASE_URL) -> bool:
    try:
        resp = httpx.get(f"{base_url}/api/tags", timeout=3.0)
        return resp.status_code == 200
    except Exception:
        return False


def _get_vram_mib() -> tuple[int, int] | None:
    """Return (total_mib, free_mib) from nvidia-smi, or None if unavailable."""
    try:
        r = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.total,memory.free",
             "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=5,
        )
        if r.returncode == 0:
            parts = r.stdout.strip().split("\n")[0].split(",")
            return int(parts[0].strip()), int(parts[1].strip())
    except Exception:
        pass
    return None


def _get_loaded_vram_bytes(base_url: str) -> int:
    """Return total VRAM bytes currently held by loaded Ollama models."""
    try:
        resp = httpx.get(f"{base_url}/api/ps", timeout=3.0)
        if resp.status_code == 200:
            return sum(m.get("size_vram", 0) for m in resp.json().get("models", []))
    except Exception:
        pass
    return 0


def _model_score(model: dict) -> tuple:
    """Rank a model for selection preference — higher tuple = better."""
    name = model["name"].lower()
    details = model.get("details", {})

    is_reasoning = int(any(f in name for f in _REASONING_FAMILIES))

    param_str = details.get("parameter_size", "0B").upper().replace("B", "")
    try:
        params = float(param_str)
    except ValueError:
        params = 0.0

    quant = details.get("quantization_level", "").upper()
    quant_rank = {"Q8": 8, "Q6": 6, "Q5": 5, "Q4": 4, "Q3": 3, "Q2": 2}.get(quant[:2], 4)

    return (is_reasoning, params, quant_rank)


def _select_ollama_model(base_url: str = _OLLAMA_BASE_URL) -> str:
    """Pick the best available Ollama model based on VRAM and model quality.

    Selection order:
    1. Already-loaded model if it ranks highest — zero cost to reuse.
    2. Largest/best-ranked model whose disk size fits in effective free VRAM
       (free VRAM + VRAM that Ollama would reclaim by unloading current models).
    3. Smallest model as a last resort if nothing fits.
    """
    try:
        resp = httpx.get(f"{base_url}/api/tags", timeout=5.0)
        models: list[dict] = resp.json().get("models", [])
    except Exception:
        return _OLLAMA_MODEL_FALLBACK

    if not models:
        return _OLLAMA_MODEL_FALLBACK
    if len(models) == 1:
        return models[0]["name"]

    ranked = sorted(models, key=_model_score, reverse=True)

    vram = _get_vram_mib()
    if vram is None:
        chosen = ranked[0]["name"]
        logger.info("VRAM detection unavailable — selecting %s by quality rank", chosen)
        return chosen

    total_mib, free_mib = vram
    loaded_bytes = _get_loaded_vram_bytes(base_url)
    # Effective headroom = what's free now + what Ollama releases by evicting loaded models
    effective_free_mib = free_mib + loaded_bytes // (1024 * 1024)

    for model in ranked:
        model_mib = model["size"] // (1024 * 1024)
        # 10% headroom for KV cache and driver overhead
        if model_mib <= effective_free_mib * 0.90:
            logger.info(
                "Selected model %s (%.1f GiB ≤ %.1f GiB effective free VRAM, total %.1f GiB)",
                model["name"], model_mib / 1024, effective_free_mib / 1024, total_mib / 1024,
            )
            return model["name"]

    # Nothing fits cleanly — use the smallest and let Ollama handle offloading
    smallest = min(models, key=lambda m: m["size"])
    logger.warning(
        "No model fits in %.1f GiB effective free VRAM — falling back to smallest: %s",
        effective_free_mib / 1024, smallest["name"],
    )
    return smallest["name"]


class OllamaClient:
    """LLM client that calls a local Ollama instance via /api/chat."""

    is_local: bool = True

    def __init__(
        self,
        model: str = _OLLAMA_MODEL_FALLBACK,
        base_url: str = _OLLAMA_BASE_URL,
        timeout: float = _OLLAMA_TIMEOUT,
    ) -> None:
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout
        self._session_calls = 0
        self._input_tokens = 0
        self._output_tokens = 0

    def _call_raw(self, messages: list[dict], force_json: bool = False) -> tuple[str, str]:
        """POST to /api/chat and return (content, thinking).

        thinking is the chain-of-thought from the `thinking` field (deepseek-r1
        native thinking support via think=True).  Empty string when unavailable.
        <think>…</think> tags are stripped from content if present as a fallback.
        """
        payload: dict = {
            "model": self._model,
            "messages": messages,
            "stream": False,
            "think": True,
        }
        if force_json:
            payload["format"] = "json"

        last_exc: Exception | None = None
        for attempt, delay in enumerate((*_OLLAMA_RETRY_DELAYS, None), start=1):
            try:
                resp = httpx.post(
                    f"{self._base_url}/api/chat",
                    json=payload,
                    timeout=self._timeout,
                )
                resp.raise_for_status()
                body = resp.json()
                msg = body["message"]
                content: str = msg.get("content", "")
                thinking: str = msg.get("thinking") or ""
                self._input_tokens += body.get("prompt_eval_count", 0)
                self._output_tokens += body.get("eval_count", 0)
                self._session_calls += 1
                # Fallback: strip inline <think>…</think> if not returned separately
                content = re.sub(r"<think>.*?</think>", "", content, flags=re.DOTALL).strip()
                return content, thinking
            except Exception as exc:
                last_exc = exc
                if delay is None:
                    break
                logger.debug(
                    "OllamaClient attempt %d failed (%s), retrying in %.0fs",
                    attempt, exc, delay,
                )
                time.sleep(delay)

        raise RuntimeError(
            f"Ollama call failed after {len(_OLLAMA_RETRY_DELAYS) + 1} attempts"
        ) from last_exc

    def _call(self, messages: list[dict], force_json: bool = False) -> str:
        content, _ = self._call_raw(messages, force_json=force_json)
        return content

    @property
    def session_usage(self) -> dict:
        return {
            "model": self._model,
            "input_tokens": self._input_tokens,
            "output_tokens": self._output_tokens,
            "calls": self._session_calls,
        }

    def complete(
        self,
        prompt: str,
        system: str | None = None,
        temperature: float | None = None,
    ) -> str:
        messages = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})
        return self._call(messages)

    def complete_structured(
        self,
        prompt: str,
        schema: dict,
        temperature: float = 0.0,
    ) -> dict:
        system = (
            "You are a structured-output assistant. "
            "Respond ONLY with valid JSON matching this schema:\n"
            + json.dumps(schema, indent=2)
            + "\nDo not include any text outside the JSON object."
        )
        messages = [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ]
        raw, thinking = self._call_raw(messages, force_json=True)

        raw = re.sub(r"^```(?:json)?\s*", "", raw.strip())
        raw = re.sub(r"\s*```$", "", raw)

        try:
            result = json.loads(raw)
        except json.JSONDecodeError:
            match = re.search(r"\{.*\}", raw, re.DOTALL)
            if match:
                result = json.loads(match.group())
            else:
                raise ValueError(f"Ollama returned non-JSON: {raw[:200]!r}")

        if thinking:
            result["_thinking"] = thinking
        return result

    def close(self) -> None:
        pass

    def __enter__(self) -> "OllamaClient":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


# Alias — all other modules import this name so swapping the backend
# only requires changing this one file.
LLMClient = OllamaClient


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------

def build_llm_client(credentials_store=None, db=None) -> "OllamaClient | None":
    """Build an LLM client for unattended automation, or None to suppress LLM.

    Returns None during the configured business-hours suppression window,
    or when Ollama is unreachable.
    """
    bh_suppress, bh_start, bh_end, bh_weekdays_only = _load_bh_settings(db)

    if bh_suppress and _in_business_hours(bh_start, bh_end, bh_weekdays_only):
        now = datetime.now(_SAST)
        logger.info(
            "LLM: business hours (%s SAST) — suppressed until %02d:00",
            now.strftime("%H:%M"),
            bh_end,
            extra={"phase": "llm", "action": "client_init", "backend": "none", "reason": "business_hours"},
        )
        return None

    if _ollama_available():
        model = _select_ollama_model()
        logger.info(
            "LLM: using Ollama (%s)",
            model,
            extra={"phase": "llm", "action": "client_init", "backend": "ollama", "model": model},
        )
        return OllamaClient(model=model)

    logger.warning(
        "LLM: Ollama unreachable — no backend available.",
        extra={"phase": "llm", "action": "client_init", "backend": "none"},
    )
    return None


def build_scoring_client(db=None) -> "OllamaClient | None":
    """Build an LLM client for explicit scoring calls.

    Same as build_llm_client() but without a credentials_store parameter.
    Business-hours suppression applies identically.
    """
    return build_llm_client(db=db)
