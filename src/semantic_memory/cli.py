"""Process entrypoints for API, migrations, and MCP transport."""

from __future__ import annotations

import sys


def run_api() -> None:
    """Serve the HTTP API (uvicorn factory)."""
    from semantic_memory.api.app import run

    run()


def run_migrate() -> None:
    """Apply Alembic migrations to head."""
    from alembic import command
    from alembic.config import Config

    from semantic_memory.config import get_settings

    cfg = get_settings()
    cfg.validate_runtime_guards()
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", cfg.sqlalchemy_database_uri)
    command.upgrade(alembic_cfg, "head")
    from semantic_memory.db import configure_engine
    from semantic_memory.services.statistics.maintenance import apply_statistics_runtime_setup

    configure_engine(cfg)
    apply_statistics_runtime_setup(cfg)


def run_mcp() -> None:
    """Run the MCP stdio transport server."""
    from semantic_memory.mcp.server import run_mcp_server

    try:
        run_mcp_server()
    except KeyboardInterrupt:
        sys.exit(0)


def run_mutation_worker() -> None:
    """Run the durable mutation worker loop."""
    import argparse
    import logging

    from semantic_memory.config import get_settings
    from semantic_memory.observability.logging import configure_logging
    from semantic_memory.services.mutation_worker_loop import run_worker_forever

    parser = argparse.ArgumentParser(description="AtlasSynapse mutation worker")
    parser.add_argument("--once", action="store_true", help="Process at most one batch and exit")
    parser.add_argument("--worker-id", default=None)
    args, _unknown = parser.parse_known_args()
    cfg = get_settings()
    cfg.validate_runtime_guards()
    configure_logging(cfg.log_level)
    logging.getLogger(__name__).info("starting mutation worker")
    try:
        run_worker_forever(settings=cfg, worker_id=args.worker_id, once=args.once)
    except KeyboardInterrupt:
        sys.exit(0)
