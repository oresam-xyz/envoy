"""
Base class and registry for job alert email adapters — Phase 5e.

Job alert adapters parse automated emails from job boards (e.g. Career Junction
instant alerts) into Job objects that are fed to the discovery pipeline. This
mirrors the BaseDiscoveryAdapter pattern: subclass, set name, apply @register_alert.

Adding a new job alert source:
    1. Create envoy/email/adapters/<source>.py
    2. Subclass BaseJobAlertAdapter, set name, implement detect() and parse()
    3. Apply @register_alert
    4. Import the module in envoy/email/adapters/__init__.py
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from envoy.discovery.schemas import Job
    from envoy.llm.client import GroqClient

_ALERT_REGISTRY: dict[str, type[BaseJobAlertAdapter]] = {}


class BaseJobAlertAdapter(ABC):
    """Contract all job alert email adapters must implement."""

    name: str = ""  # subclasses must override

    @abstractmethod
    def detect(self, sender: str, subject: str, body: str) -> bool:
        """Return True if this adapter recognises the email as a job alert it can parse.

        Keep this cheap — it is called for every inbound message before classification.
        Sender domain matching is the primary gate; subject/body patterns are secondary.
        """

    @abstractmethod
    def parse(self, headers: dict[str, str], body: str) -> "Job | None":
        """Parse a matched email into a Job object.

        Return None if parsing fails (e.g. unexpected email format). The caller
        will fall through to normal email classification rather than dropping the
        message silently.
        """

    def set_llm_client(self, llm: "GroqClient | None") -> None:  # noqa: ARG002
        """Inject an LLM client after instantiation.

        Override in subclasses that need LLM access (e.g. spam filtering).
        The default is a no-op so adapters that don't need LLM are unaffected.
        """

    def parse_all(self, headers: dict[str, str], body: str) -> "list[Job]":
        """Parse a matched email into zero or more Job objects.

        Default implementation wraps parse() — adapters that receive multi-job
        digest emails (e.g. Executive Placements) should override this directly.
        """
        job = self.parse(headers, body)
        return [job] if job is not None else []


def register_alert(cls: type[BaseJobAlertAdapter]) -> type[BaseJobAlertAdapter]:
    """Decorator that registers an alert adapter in the global registry.

    Raises ValueError for empty or duplicate adapter names.
    """
    if not cls.name:
        raise ValueError(
            f"Alert adapter {cls.__qualname__} must define a non-empty `name` class attribute"
        )
    if cls.name in _ALERT_REGISTRY:
        raise ValueError(
            f"Duplicate alert adapter name: {cls.name!r} — "
            f"already registered by {_ALERT_REGISTRY[cls.name].__qualname__}"
        )
    _ALERT_REGISTRY[cls.name] = cls
    return cls


def get_alert_adapters(
    enabled: dict[str, bool] | None = None,
) -> list[BaseJobAlertAdapter]:
    """Return instantiated instances of registered alert adapters.

    Pass *enabled* to filter by name — adapters whose name maps to ``False``
    are excluded.  ``None`` (default) returns all adapters unchanged.
    """
    return [
        cls()
        for name, cls in _ALERT_REGISTRY.items()
        if enabled is None or enabled.get(name, True)
    ]
