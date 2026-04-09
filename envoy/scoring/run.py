"""Scoring stage CLI entry point.

Runs as a standalone oneshot process — no ATS adapters or browser required.

Usage:
    python -m envoy.scoring.run [--force] [--db PATH] [--config PATH]
"""

from __future__ import annotations

import argparse
from pathlib import Path

from envoy.config import load_config, load_config_from_db
from envoy.database.migration import apply_migration
from envoy.database.tracker import DatabaseTracker, _DEFAULT_DB
from envoy.logging_setup import setup_logging
from envoy.scoring.rescore import rescore_stale


def main() -> None:
    parser = argparse.ArgumentParser(description="Rescore stale jobs")
    parser.add_argument("--force", action="store_true", help="Rescore all non-disqualified jobs")
    parser.add_argument("--db", default=None, help="Path to SQLite DB")
    parser.add_argument("--config", default="config.yaml", help="Path to config.yaml")
    args = parser.parse_args()

    setup_logging()

    db_path = Path(args.db).expanduser() if args.db else _DEFAULT_DB
    apply_migration(db_path)

    with DatabaseTracker(db_path) as db:
        config_path = Path(args.config)
        if config_path.exists():
            yaml_config = load_config(config_path)
            db.seed_settings_from_config(yaml_config)

        config = load_config_from_db(db)
        result = rescore_stale(config, db, force=args.force)

    print(result)


if __name__ == "__main__":
    main()
