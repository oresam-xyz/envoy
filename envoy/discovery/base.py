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
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from envoy.discovery.schemas import Job

if TYPE_CHECKING:
    from envoy.config import AppConfig

logger = logging.getLogger("envoy.discovery.base")

_REGISTRY: dict[str, type[BaseDiscoveryAdapter]] = {}


class BaseDiscoveryAdapter(ABC):
    """Contract all discovery adapters must implement."""

    name: str = ""  # subclasses must override
    skip_enrichment: bool = False  # set True for synthetic/test adapters (e.g. mock_board)
    secondary: bool = False  # True = runs after primaries; reads board tokens from DB

    @abstractmethod
    def requires_credentials(self) -> bool:
        """Return True if this adapter needs credentials to operate."""

    @abstractmethod
    def fetch(self) -> list[Job]:
        """Fetch and return normalised job listings from the source."""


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
