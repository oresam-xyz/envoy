"""
Base adapter interface and registry for discovery sources.

All discovery adapters must:
1. Subclass BaseDiscoveryAdapter
2. Set a non-empty ``name`` class attribute
3. Be decorated with ``@register``
4. Implement ``requires_credentials()`` and ``fetch()``

The ``name`` class attribute is the canonical source identifier and must match
the corresponding field name in ``DiscoverySourcesConfig`` exactly.
For example: ``name = "hn_who_is_hiring"`` ↔ ``DiscoverySourcesConfig.hn_who_is_hiring``.

Registry population is driven by import side-effects — importing
``envoy.discovery.adapters`` triggers all ``@register`` decorators.

## HTTP block detection

BaseDiscoveryAdapter provides built-in 403/block tracking that any adapter can
opt into by calling three methods:

    def fetch(self) -> list[Job]:
        if self._is_blocked():
            return []
        ...
        # inside your HTTP layer, when you get a 403:
        self._signal_http_block()
        # in your term/page loop:
        if self._blocked_this_run:
            break
        ...
        # at the end:
        if self._blocked_this_run:
            self._record_failed_run()
        elif jobs:
            self._clear_block_counter()

State is persisted in DB settings under ``discovery.<name>.*`` keys so that
the cooldown survives across process restarts.
"""

from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING

from envoy.discovery.schemas import Job

if TYPE_CHECKING:
    from envoy.config import AppConfig
    from envoy.database.tracker import DatabaseTracker

logger = logging.getLogger("envoy.discovery.base")

_REGISTRY: dict[str, type[BaseDiscoveryAdapter]] = {}

_BLOCK_THRESHOLD = 3       # consecutive failed runs before cooldown
_BLOCK_COOLDOWN_HOURS = 24


class BaseDiscoveryAdapter(ABC):
    """Contract all discovery adapters must implement."""

    name: str = ""  # subclasses must override
    skip_enrichment: bool = False  # set True for synthetic/test adapters (e.g. mock_board)
    secondary: bool = False  # True = runs after primaries; reads board tokens from DB
    requires_browser: bool = False  # True = needs BrowserManager; run serially, not concurrently

    # Subclasses may override these to tune per-source thresholds
    block_threshold: int = _BLOCK_THRESHOLD
    block_cooldown_hours: int = _BLOCK_COOLDOWN_HOURS

    # Set by __init__ in subclasses that accept a db parameter
    _db: "DatabaseTracker | None" = None

    @abstractmethod
    def requires_credentials(self) -> bool:
        """Return True if this adapter needs credentials to operate."""

    @abstractmethod
    def fetch(self) -> list[Job]:
        """Fetch and return normalised job listings from the source."""

    # ── HTTP block tracking ────────────────────────────────────────────────────

    @property
    def _blocked_this_run(self) -> bool:
        return getattr(self, "_blocked_this_run_flag", False)

    def _signal_http_block(self) -> None:
        """Call when a 403 (or equivalent block) is received from the source."""
        self._blocked_this_run_flag = True

    def _is_blocked(self) -> bool:
        """Return True if we are within a cooldown window from a prior block."""
        if self._db is None:
            return False
        blocked_until_str = self._db.get_setting(f"discovery.{self.name}.blocked_until")
        if not blocked_until_str:
            return False
        try:
            blocked_until = datetime.fromisoformat(blocked_until_str)
            if datetime.now(timezone.utc) < blocked_until:
                logger.warning(
                    "%s blocked (403 cooldown) until %s — skipping this run",
                    self.name,
                    blocked_until.isoformat(),
                    extra={"phase": "discovery", "action": "blocked_cooldown", "source": self.name},
                )
                return True
            # Cooldown expired — reset so we try again
            self._db.set_setting(f"discovery.{self.name}.blocked_until", "")
            self._db.set_setting(f"discovery.{self.name}.consecutive_403_runs", "0")
        except Exception:
            pass
        return False

    def _record_failed_run(self) -> None:
        """Increment the failure counter; impose cooldown + review item at threshold."""
        if self._db is None:
            return
        try:
            count = int(
                self._db.get_setting(f"discovery.{self.name}.consecutive_403_runs") or "0"
            ) + 1
        except (ValueError, TypeError):
            count = 1
        self._db.set_setting(f"discovery.{self.name}.consecutive_403_runs", str(count))

        if count >= self.block_threshold:
            blocked_until = datetime.now(timezone.utc) + timedelta(hours=self.block_cooldown_hours)
            self._db.set_setting(
                f"discovery.{self.name}.blocked_until", blocked_until.isoformat()
            )
            logger.error(
                "%s: %d consecutive blocked runs — pausing for %dh until %s",
                self.name,
                count,
                self.block_cooldown_hours,
                blocked_until.isoformat(),
                extra={"phase": "discovery", "action": "block_imposed", "source": self.name},
            )
            existing = self._db.get_pending_review_items(type="source_blocked")
            source_key = f'"{self.name}"'
            if not any(
                r["payload_original"] and source_key in r["payload_original"]
                for r in existing
            ):
                self._db.create_review_item(
                    type="source_blocked",
                    payload_original={
                        "source": self.name,
                        "consecutive_failures": count,
                        "blocked_until": blocked_until.isoformat(),
                        "message": (
                            f"{self.name} returned no results for {count} consecutive runs. "
                            f"Likely a 403 / bot-block. Paused until {blocked_until.isoformat()}."
                        ),
                    },
                    reason=f"{self.name}: {count} consecutive failed runs (bot block suspected)",
                )

    def _clear_block_counter(self) -> None:
        """Call after a successful harvest to reset the failure counter."""
        if self._db is not None:
            self._db.set_setting(f"discovery.{self.name}.consecutive_403_runs", "0")


def register(cls: type[BaseDiscoveryAdapter]) -> type[BaseDiscoveryAdapter]:
    """Decorator that registers an adapter class in the global registry.

    Raises ValueError for empty or duplicate adapter names.
    """
    if not cls.name:
        raise ValueError(
            f"Adapter {cls.__qualname__} must define a non-empty `name` class attribute"
        )
    if cls.name in _REGISTRY:
        raise ValueError(
            f"Duplicate adapter name: {cls.name!r} — "
            f"already registered by {_REGISTRY[cls.name].__qualname__}"
        )
    _REGISTRY[cls.name] = cls
    return cls


def get_enabled_adapters(
    config: AppConfig,
    browser=None,
    db=None,
    llm=None,
) -> tuple[list[BaseDiscoveryAdapter], list[BaseDiscoveryAdapter]]:
    """Return (primary_adapters, secondary_adapters) for all sources enabled in config.

    Primary adapters fetch from external platforms and write board tokens to the DB.
    Secondary adapters read board tokens from the DB and fetch those boards directly.
    The orchestrator must run primaries before secondaries.

    Sources enabled in config but not present in the registry are logged as
    warnings and skipped — never raise.

    Args:
        browser: Optional BrowserManager, injected into adapters that accept it.
        db:      Optional DatabaseTracker, injected into secondary adapters that need it.
    """
    import inspect
    sources = config.discovery.sources
    enabled_names = [name for name, flag in sources.model_dump().items() if flag]
    primaries: list[BaseDiscoveryAdapter] = []
    secondaries: list[BaseDiscoveryAdapter] = []

    for name in enabled_names:
        if name not in _REGISTRY:
            logger.warning(
                "Discovery source %r is enabled in config but has no registered adapter",
                name,
                extra={"phase": "discovery", "action": "unknown_source"},
            )
            continue
        adapter_cls = _REGISTRY[name]
        sig = inspect.signature(adapter_cls.__init__)
        kwargs: dict = {}
        if "browser" in sig.parameters and browser is not None:
            kwargs["browser"] = browser
        if "llm" in sig.parameters and llm is not None:
            kwargs["llm"] = llm
        if "db" in sig.parameters:
            if db is not None:
                kwargs["db"] = db
            elif adapter_cls.secondary:
                # Secondary adapters require DB to read board tokens — skip if not provided
                logger.debug(
                    "Skipping secondary adapter %r — no DatabaseTracker provided",
                    name,
                    extra={"phase": "discovery", "action": "skip_secondary"},
                )
                continue
            # Primary adapters with optional db: pass nothing, adapter handles db=None safely
        instance = adapter_cls(config, **kwargs)  # type: ignore[call-arg]
        if adapter_cls.secondary:
            secondaries.append(instance)
        else:
            primaries.append(instance)

    return primaries, secondaries
