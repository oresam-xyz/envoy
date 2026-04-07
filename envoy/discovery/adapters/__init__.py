"""Import all adapter modules to trigger @register side-effects."""

from envoy.discovery.adapters import (  # noqa: F401
    careerjunction,
    emerge,
    executive_placements,
    greenhouse,
    hire_resolve,
    hn_who_is_hiring,
    indeed,
    jobspy,
    lever,
    mock_board,
    pnet,
    remoteok,
    remotive,
    smartrecruiters,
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
    "smartrecruiters",
    "careerjunction",
    "pnet",
    "executive_placements",
    "emerge",
    "hire_resolve",
]
