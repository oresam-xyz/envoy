"""Import all alert adapter modules to trigger @register_alert side-effects."""

from envoy.email.adapters import careerjunction  # noqa: F401
from envoy.email.adapters import executive_placements  # noqa: F401
from envoy.email.adapters import fiverr  # noqa: F401
from envoy.email.adapters import twine  # noqa: F401

__all__ = ["careerjunction", "executive_placements", "fiverr", "twine"]
