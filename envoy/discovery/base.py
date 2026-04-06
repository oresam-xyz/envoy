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


def get_enabled_adapters(config: AppConfig, browser=None) -> list[BaseDiscoveryAdapter]:
    """Return instantiated adapters for all sources enabled in config.

    Sources enabled in config but not present in the registry are logged as
    warnings and skipped — never raise.

    Args:
        browser: Optional BrowserManager, passed to adapters that accept it
                 (e.g. IndeedDiscoveryAdapter).
    """
    import inspect
    sources = config.discovery.sources
    enabled_names = [name for name, flag in sources.model_dump().items() if flag]
    adapters: list[BaseDiscoveryAdapter] = []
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
        if "browser" in sig.parameters and browser is not None:
            adapters.append(adapter_cls(config, browser=browser))  # type: ignore[call-arg]
        else:
            adapters.append(adapter_cls(config))  # type: ignore[call-arg]
    return adapters
