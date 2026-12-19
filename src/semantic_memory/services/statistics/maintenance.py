"""Scheduled usage aggregation, retention, and statistics grants."""

from __future__ import annotations

import logging
import threading

from semantic_memory.config import Settings, get_settings
from semantic_memory.db import get_session_factory
from semantic_memory.services.actors import ActorService
from semantic_memory.services.statistics.usage import run_usage_maintenance

logger = logging.getLogger(__name__)

_stop = threading.Event()
_thread: threading.Thread | None = None


def apply_statistics_runtime_setup(settings: Settings | None = None) -> None:
    """Grant configured statistics capabilities. Failures are logged, not raised."""
    cfg = settings or get_settings()
    session = get_session_factory()()
    try:
        ActorService(session, settings=cfg).apply_configured_statistics_grants()
        session.commit()
    except Exception:
        session.rollback()
        logger.warning("statistics capability grant failed", exc_info=True)
    finally:
        session.close()


def _loop(settings: Settings) -> None:
    while not _stop.wait(settings.usage_maintenance_interval_seconds):
        try:
            run_usage_maintenance(settings)
        except Exception:
            logger.warning("usage maintenance iteration failed", exc_info=True)


def start_usage_maintenance(settings: Settings | None = None) -> None:
    """Start the API/MCP maintenance thread once per process."""
    global _thread
    cfg = settings or get_settings()
    apply_statistics_runtime_setup(cfg)
    try:
        run_usage_maintenance(cfg)
    except Exception:
        logger.warning("initial usage maintenance failed", exc_info=True)
    if not cfg.usage_maintenance_enabled:
        return
    if _thread is not None and _thread.is_alive():
        return
    _stop.clear()
    _thread = threading.Thread(
        target=_loop,
        args=(cfg,),
        name="usage-maintenance",
        daemon=True,
    )
    _thread.start()


def stop_usage_maintenance() -> None:
    _stop.set()
    thread = _thread
    if thread is not None:
        thread.join(timeout=2)
