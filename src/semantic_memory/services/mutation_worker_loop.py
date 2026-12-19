"""Autonomous mutation worker process loop (Milestone J)."""

from __future__ import annotations

import logging
import signal
import time
import uuid

from semantic_memory.config import Settings, get_settings
from semantic_memory.db import configure_engine, get_session_factory
from semantic_memory.services.mutation_worker import MutationWorker

logger = logging.getLogger(__name__)


def run_worker_forever(
    *,
    settings: Settings | None = None,
    worker_id: str | None = None,
    once: bool = False,
) -> None:
    """Poll PostgreSQL for accepted/expired-lease plans until stopped."""
    cfg = settings or get_settings()
    if not cfg.mutation_worker_enabled:
        raise RuntimeError("MUTATION_WORKER_ENABLED is false")

    configure_engine(cfg)
    factory = get_session_factory()
    wid = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
    stop = {"flag": False}

    def _stop(*_args: object) -> None:
        stop["flag"] = True

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)

    logger.info("mutation worker starting id=%s poll=%ss", wid, cfg.mutation_worker_poll_seconds)
    while not stop["flag"]:
        processed: list[uuid.UUID] = []
        session = factory()
        try:
            worker = MutationWorker(session, worker_id=wid, settings=cfg)
            processed = worker.run_once(limit=cfg.mutation_worker_batch_size)
            session.commit()
            try:
                from semantic_memory.services.statistics.usage import run_usage_maintenance

                run_usage_maintenance(cfg)
            except Exception:  # noqa: BLE001
                logger.exception("usage maintenance failed")
        except Exception:  # noqa: BLE001
            logger.exception("mutation worker iteration failed")
            session.rollback()
        finally:
            session.close()

        if once:
            break
        if not processed:
            time.sleep(cfg.mutation_worker_poll_seconds)
    logger.info("mutation worker stopped id=%s", wid)
