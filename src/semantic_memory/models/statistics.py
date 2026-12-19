"""Operational statistics and usage telemetry models. Not ULKM knowledge."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from semantic_memory.models.base import Base, UUIDPrimaryKeyMixin


class ConsumerRequestEvent(Base, UUIDPrimaryKeyMixin):
    """One consumer request at the HTTP or MCP service boundary."""

    __tablename__ = "consumer_request_event"
    __table_args__ = (
        CheckConstraint("interface IN ('http', 'mcp')", name="interface"),
        CheckConstraint("access_class IN ('read', 'write')", name="access_class"),
        CheckConstraint("outcome IN ('success', 'error', 'rejected')", name="outcome"),
        CheckConstraint("attempt_kind IN ('first', 'retry')", name="attempt_kind"),
        Index("ix_consumer_request_event_occurred_at", "occurred_at"),
        Index("ix_consumer_request_event_operation_name", "operation_name"),
        Index("ix_consumer_request_event_actor_key", "actor_key"),
        Index("ix_consumer_request_event_explicit_entity_id", "explicit_entity_id"),
        Index(
            "ix_consumer_request_event_idempotency",
            "actor_key",
            "operation_name",
            "idempotency_key",
        ),
    )

    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    interface: Mapped[str] = mapped_column(String(16), nullable=False)
    operation_name: Mapped[str] = mapped_column(Text, nullable=False)
    actor_key: Mapped[str | None] = mapped_column(Text)
    consumer_key: Mapped[str] = mapped_column(Text, nullable=False)
    access_class: Mapped[str] = mapped_column(String(16), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    duration_ms: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False)
    returned_entity_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    returned_statement_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    empty_result: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    explicit_entity_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    request_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    trace_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    idempotency_key: Mapped[str | None] = mapped_column(Text)
    attempt_kind: Mapped[str] = mapped_column(String(16), nullable=False, default="first")
    logical_write: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)


class UsageDailyAggregate(Base, UUIDPrimaryKeyMixin):
    """Long-term daily usage totals derived from consumer request events."""

    __tablename__ = "usage_daily_aggregate"
    __table_args__ = (
        UniqueConstraint(
            "day",
            "interface",
            "operation_name",
            "actor_key",
            "access_class",
            "outcome",
            name="uq_usage_daily_aggregate_bucket",
        ),
        Index("ix_usage_daily_aggregate_day", "day"),
    )

    day: Mapped[date] = mapped_column(Date, nullable=False)
    interface: Mapped[str] = mapped_column(String(16), nullable=False)
    operation_name: Mapped[str] = mapped_column(Text, nullable=False)
    actor_key: Mapped[str] = mapped_column(Text, nullable=False, default="")
    access_class: Mapped[str] = mapped_column(String(16), nullable=False)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False)
    request_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    empty_result_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    returned_entity_sum: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    returned_statement_sum: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_ms_sum: Mapped[Decimal] = mapped_column(Numeric(16, 3), nullable=False, default=0)
    duration_ms_max: Mapped[Decimal] = mapped_column(Numeric(12, 3), nullable=False, default=0)
    logical_write_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class UsageTelemetryStatus(Base):
    """Singleton counters for telemetry completeness."""

    __tablename__ = "usage_telemetry_status"
    __table_args__ = (CheckConstraint("id = 1", name="singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recorded_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    dropped_count: Mapped[int] = mapped_column(BigInteger, nullable=False, default=0)
    last_recorded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_dropped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_maintenance_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
