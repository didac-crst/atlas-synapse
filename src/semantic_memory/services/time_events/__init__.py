"""TimeEvents functional domain (Milestone K)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from semantic_memory.services.time_events.service import TimeEventService

__all__ = ["TimeEventService"]


def __getattr__(name: str):
    if name == "TimeEventService":
        from semantic_memory.services.time_events.service import TimeEventService as _Svc

        return _Svc
    raise AttributeError(name)
