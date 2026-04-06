"""Import all adapter modules to trigger @register side-effects."""

from envoy.discovery.adapters import (  # noqa: F401
    greenhouse,
    hn_who_is_hiring,
    indeed,
    jobspy,
    lever,
    mock_board,
    remoteok,
    remotive,
)

__all__ = [
    "remoteok",
    "remotive",
    "hn_who_is_hiring",
    "greenhouse",
    "lever",
    "jobspy",
    "indeed",
    "mock_board",
]
