"""Import all alert adapter modules to trigger @register_alert side-effects."""

from envoy.email.adapters import careerjunction  # noqa: F401

__all__ = ["careerjunction"]
