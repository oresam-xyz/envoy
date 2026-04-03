"""
IP rotation utility.

Runs a configurable shell command to trigger a VPN/proxy rotation, then waits
for the connection to be re-established before returning. Designed to be used
by any discovery adapter that needs to rotate IPs between requests.

Usage:
    rotator = IPRotator(command="mullvad relay set location us", wait_seconds=10)
    rotator.rotate()
"""

from __future__ import annotations

import logging
import subprocess
import time

logger = logging.getLogger("job_agent.utils.ip_rotator")


class IPRotator:
    """Rotate the outgoing IP address by running a shell command."""

    def __init__(self, command: str, wait_seconds: int) -> None:
        self._command = command
        self._wait_seconds = wait_seconds

    def rotate(self) -> None:
        """Execute the rotation command and wait for reconnection."""
        logger.info(
            "Rotating IP: running command and waiting %ds",
            self._wait_seconds,
            extra={"action": "ip_rotate"},
        )
        subprocess.run(self._command, shell=True, check=True)
        time.sleep(self._wait_seconds)
