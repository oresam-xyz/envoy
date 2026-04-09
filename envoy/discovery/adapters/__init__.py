"""Import all adapter modules to trigger @register side-effects."""

from envoy.discovery.adapters import (  # noqa: F401
    careerjunction,
    emerge,
    executive_placements,
    freelancer,
    greenhouse,
    hire_resolve,
    hn_who_is_hiring,
    lever,
    mock_board,
    peopleperhour,
    pnet,
    remotive,
    smartrecruiters,
    twine,
    wellfound,
)

__all__ = [
    "remotive",
    "hn_who_is_hiring",
    "greenhouse",
    "lever",
    "mock_board",
    "smartrecruiters",
    "careerjunction",
    "pnet",
    "executive_placements",
    "emerge",
    "hire_resolve",
    "wellfound",
    "peopleperhour",
    "freelancer",
    "twine",
]
