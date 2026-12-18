"""Control-plane notification inbox (ADR-013)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from semantic_memory.models.base import Base, CreatedAtMixin, UUIDPrimaryKeyMixin
from semantic_memory.models.enums import NotificationKind


class Notification(Base, UUIDPrimaryKeyMixin, CreatedAtMixin):
    """Persistent inbox row; not ULKM knowledge."""

    __tablename__ = "notification"
    __table_args__ = (
        CheckConstraint(
            "kind IN (" + ", ".join(repr(v.value) for v in NotificationKind) + ")",
            name="kind",
        ),
        Index("ix_notification_recipient_created", "recipient_actor_id", "created_at"),
        Index("ix_notification_recipient_unread", "recipient_actor_id", "acknowledged_at"),
        Index("ix_notification_plan_id", "plan_id"),
        Index("ix_notification_initiated_by", "initiated_by_actor_id"),
    )

    recipient_actor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("actor.id"), nullable=False
    )
    initiated_by_actor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("actor.id"), nullable=False
    )
    acknowledged_by_actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("actor.id")
    )
    acknowledged_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str] = mapped_column(Text, nullable=False)
    body: Mapped[str | None] = mapped_column(Text)
    plan_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("execution_plan.id")
    )
    payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
