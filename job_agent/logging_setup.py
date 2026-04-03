"""
Structured JSON logging setup.

Log level is controlled by the JOB_AGENT_LOG_LEVEL environment variable (default: INFO).
Logs are written to stdout and to a rotating file at ~/.job-agent/logs/agent.log.

Usage:
    from job_agent.logging_setup import setup_logging
    logger = setup_logging()
    logger.info("Starting", extra={"phase": "orchestrator", "action": "startup"})

All job_agent modules should obtain their logger with:
    import logging
    logger = logging.getLogger("job_agent.<module_name>")

Log record fields:
    timestamp, level, logger, phase, action, job_id, message
"""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
from datetime import datetime, timezone
from pathlib import Path


class _JsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON objects."""

    def format(self, record: logging.LogRecord) -> str:
        doc: dict = {
            "timestamp": datetime.fromtimestamp(record.created, tz=timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "phase": getattr(record, "phase", None),
            "action": getattr(record, "action", None),
            "job_id": getattr(record, "job_id", None),
            "message": record.getMessage(),
        }
        if record.exc_info:
            doc["exc_info"] = self.formatException(record.exc_info)
        return json.dumps({k: v for k, v in doc.items() if v is not None})


def setup_logging(log_dir: Path | None = None) -> logging.Logger:
    """Configure and return the root job_agent logger.

    Call once at application startup. Subsequent calls to getLogger("job_agent.*")
    will inherit the handlers configured here.
    """
    level_name = os.environ.get("JOB_AGENT_LOG_LEVEL", "INFO").upper()
    level = getattr(logging, level_name, logging.INFO)

    root = logging.getLogger("job_agent")
    root.setLevel(level)

    if root.handlers:
        # Already configured (e.g., during tests) — don't add duplicate handlers
        return root

    formatter = _JsonFormatter()

    # stdout handler
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    root.addHandler(stream_handler)

    # rotating file handler
    if log_dir is None:
        log_dir = Path.home() / ".job-agent" / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / "agent.log"

    file_handler = logging.handlers.RotatingFileHandler(
        log_file,
        maxBytes=10 * 1024 * 1024,  # 10 MB
        backupCount=5,
        encoding="utf-8",
    )
    file_handler.setFormatter(formatter)
    root.addHandler(file_handler)

    return root
