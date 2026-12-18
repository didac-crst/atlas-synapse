"""Schemas for the control-plane notification inbox."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from semantic_memory.models.enums import NotificationKind
from semantic_memory.schemas.common import MutationEnvelope


class NotificationView(BaseModel):
    notification_id: uuid.UUID
    kind: NotificationKind
    title: str
    body: str | None = None
    plan_id: uuid.UUID | None = None
    recipient_actor_id: uuid.UUID
    initiated_by_actor_id: uuid.UUID
    acknowledged_by_actor_id: uuid.UUID | None = None
    acknowledged_at: datetime | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class ListNotificationsRequest(BaseModel):
    actor_key: str = Field(min_length=1)
    recipient_actor_key: str | None = None
    unread_only: bool = True
    limit: int = Field(default=50, ge=1, le=500)


class AcknowledgeNotificationsRequest(MutationEnvelope):
    notification_ids: list[uuid.UUID] = Field(min_length=1)
