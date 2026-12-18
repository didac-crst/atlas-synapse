"""Control-plane execution plans for the universal prepare/commit engine."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from semantic_memory.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin
from semantic_memory.models.enums import CommitPolicy, ExecutionMode, ExecutionPlanStatus


class ExecutionPlan(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    """Immutable READY plan after prepare; applied by commit (ADR-012)."""

    __tablename__ = "execution_plan"
    __table_args__ = (
        CheckConstraint(
            "status IN ("
            + ", ".join(repr(v.value) for v in ExecutionPlanStatus)
            + ")",
            name="status",
        ),
        CheckConstraint(
            "execution_mode IN (" + ", ".join(repr(v.value) for v in ExecutionMode) + ")",
            name="execution_mode",
        ),
        CheckConstraint(
            "commit_policy IN (" + ", ".join(repr(v.value) for v in CommitPolicy) + ")",
            name="commit_policy",
        ),
        UniqueConstraint(
            "actor_id",
            "idempotency_key",
            name="uq_execution_plan_actor_idempotency_key",
        ),
        Index("ix_execution_plan_status", "status"),
        Index("ix_execution_plan_actor_id", "actor_id"),
        Index("ix_execution_plan_request_id", "request_id"),
        Index("ix_execution_plan_lease_expires_at", "lease_expires_at"),
        Index("ix_execution_plan_recipient_actor_id", "recipient_actor_id"),
    )

    actor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("actor.id"), nullable=False
    )
    recipient_actor_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("actor.id")
    )
    request_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default=ExecutionPlanStatus.PREPARING.value
    )
    execution_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default=ExecutionMode.SYNC.value
    )
    commit_policy: Mapped[str] = mapped_column(
        String(16), nullable=False, default=CommitPolicy.EXPLICIT.value
    )
    intent_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    ops_json: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    assumptions_json: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    assumption_hash: Mapped[str | None] = mapped_column(Text)
    client_id_map_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    blockers_json: Mapped[list[Any]] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    result_json: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    committed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Milestone J worker lease / crash recovery
    lease_owner: Mapped[str | None] = mapped_column(Text)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
