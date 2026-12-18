"""Functional TimeEvents domain (ADR-014 / Milestone K)."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    PrimaryKeyConstraint,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import TSTZRANGE, UUID
from sqlalchemy.orm import Mapped, mapped_column

from semantic_memory.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from semantic_memory.models.enums import TimeEventPrecision


class TimeEvent(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Authoritative occurrence record — not a ULKM projection."""

    __tablename__ = "time_event"
    __table_args__ = (
        CheckConstraint(
            "precision IN ("
            + ", ".join(repr(v.value) for v in TimeEventPrecision)
            + ")",
            name="precision",
        ),
        CheckConstraint("start_at < end_at", name="half_open_bounds"),
        Index("ix_time_event_occurrence", "occurrence", postgresql_using="gist"),
        Index("ix_time_event_start_at", "start_at"),
        Index("ix_time_event_created_by_actor_id", "created_by_actor_id"),
        Index("ix_time_event_source_id", "source_id"),
    )

    title: Mapped[str] = mapped_column(Text, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    precision: Mapped[str] = mapped_column(String(16), nullable=False)
    start_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    occurrence: Mapped[object] = mapped_column(TSTZRANGE, nullable=False)
    created_by_actor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("actor.id"), nullable=False
    )
    updated_by_actor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("actor.id"), nullable=False
    )
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source.id", ondelete="SET NULL")
    )


class TimeEventEntity(Base):
    """Untyped functional 'concerns' association (N:N)."""

    __tablename__ = "time_event_entity"
    __table_args__ = (
        PrimaryKeyConstraint("time_event_id", "entity_id", name="pk_time_event_entity"),
        # Reverse traversal; forward covered by PK leading column.
        Index("ix_time_event_entity_entity_id", "entity_id"),
    )

    time_event_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("time_event.id", ondelete="CASCADE"),
        nullable=False,
    )
    entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("entity.id", ondelete="RESTRICT"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=text("now()"),
    )
