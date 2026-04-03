# TODO (Phase 6): Implement the autonomous application loop, rate limiting, and scheduling.
"""
Core orchestrator stub.

The orchestrator ties all components together into an autonomous loop:
    1. Discover new job listings via job board adapters
    2. Score listings against candidate preferences
    3. Apply to qualifying jobs via ATS adapters
    4. Monitor inbox for responses and classify/forward emails
    5. Respect rate limits and polling intervals from config

See Phase 6 in the project roadmap.
"""

from __future__ import annotations

import logging

from job_agent.logging_setup import setup_logging

logger = logging.getLogger("job_agent.orchestrator")


def main() -> None:
    """Entry point for the job-agent CLI."""
    setup_logging()
    logger.info(
        "Job agent started",
        extra={"phase": "orchestrator", "action": "startup"},
    )
    # TODO (Phase 6): Load config, initialize components, start the autonomous loop.
    logger.info(
        "Orchestrator is a stub — implementation pending Phase 6",
        extra={"phase": "orchestrator", "action": "stub"},
    )


if __name__ == "__main__":
    main()
