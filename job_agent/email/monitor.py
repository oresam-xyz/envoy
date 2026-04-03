# TODO (Phase 5): Implement Gmail API integration, rejection classifier, and forwarding.
"""
Email monitor stub.

This module will handle:
- Polling the dedicated job-application inbox via Gmail API
- Classifying inbound emails as rejection vs. non-rejection
- Forwarding non-rejection emails to the candidate's personal address

See Phase 5 in the project roadmap.
"""

from __future__ import annotations


class EmailMonitor:
    """Monitors a dedicated inbox and routes inbound emails. (Phase 5 stub)"""

    def __init__(self) -> None:
        # TODO (Phase 5): Initialize Gmail API client using credentials store.
        pass

    def poll(self) -> list[dict]:
        """Fetch new inbound emails from the dedicated inbox.

        Returns:
            List of raw email dicts (sender, subject, body, received_at, message_id).
        """
        # TODO (Phase 5): Implement Gmail API polling.
        raise NotImplementedError("EmailMonitor.poll() is not yet implemented (Phase 5)")

    def classify(self, email: dict) -> str:
        """Classify a single email as 'rejection' or 'non-rejection'.

        Args:
            email: Raw email dict as returned by poll().

        Returns:
            'rejection' or 'non-rejection'
        """
        # TODO (Phase 5): Implement rejection classifier (keyword heuristic + LLM fallback).
        raise NotImplementedError("EmailMonitor.classify() is not yet implemented (Phase 5)")

    def forward(self, email: dict, to_address: str) -> None:
        """Forward an email to the candidate's personal address.

        Args:
            email:      Raw email dict.
            to_address: Destination email address.
        """
        # TODO (Phase 5): Implement Gmail API send/forward.
        raise NotImplementedError("EmailMonitor.forward() is not yet implemented (Phase 5)")
