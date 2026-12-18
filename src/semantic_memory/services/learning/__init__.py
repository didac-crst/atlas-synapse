"""Learning functional domain (Milestone L)."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from semantic_memory.services.learning.service import LearningService

__all__ = ["LearningService"]


def __getattr__(name: str):
    if name == "LearningService":
        from semantic_memory.services.learning.service import LearningService as _Svc

        return _Svc
    raise AttributeError(name)
