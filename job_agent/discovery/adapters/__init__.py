"""Import all adapter modules to trigger @register side-effects."""

from job_agent.discovery.adapters import (  # noqa: F401
    greenhouse,
    hn_who_is_hiring,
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
    "mock_board",
]
