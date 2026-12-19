"""Add operational usage telemetry tables for the Statistics Service.

Revision ID: o1a2b3c4d5e6
Revises: n1a2b3c4d5e6
Create Date: 2026-12-19 18:40:00.000000

These tables are operational telemetry, not ULKM knowledge.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "o1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "n1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "consumer_request_event",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("interface", sa.String(length=16), nullable=False),
        sa.Column("operation_name", sa.Text(), nullable=False),
        sa.Column("actor_key", sa.Text(), nullable=True),
        sa.Column("consumer_key", sa.Text(), nullable=False),
        sa.Column("access_class", sa.String(length=16), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("duration_ms", sa.Numeric(12, 3), nullable=False),
        sa.Column("returned_entity_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("returned_statement_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("empty_result", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("explicit_entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("request_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("trace_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint("interface IN ('http', 'mcp')", name="interface"),
        sa.CheckConstraint("access_class IN ('read', 'write')", name="access_class"),
        sa.CheckConstraint(
            "outcome IN ('success', 'error', 'rejected')",
            name="outcome",
        ),
    )
    op.create_index(
        "ix_consumer_request_event_occurred_at",
        "consumer_request_event",
        ["occurred_at"],
    )
    op.create_index(
        "ix_consumer_request_event_operation_name",
        "consumer_request_event",
        ["operation_name"],
    )
    op.create_index(
        "ix_consumer_request_event_actor_key",
        "consumer_request_event",
        ["actor_key"],
    )
    op.create_index(
        "ix_consumer_request_event_explicit_entity_id",
        "consumer_request_event",
        ["explicit_entity_id"],
    )

    op.create_table(
        "usage_daily_aggregate",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("interface", sa.String(length=16), nullable=False),
        sa.Column("operation_name", sa.Text(), nullable=False),
        sa.Column("actor_key", sa.Text(), nullable=False, server_default=""),
        sa.Column("access_class", sa.String(length=16), nullable=False),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("request_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("empty_result_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("returned_entity_sum", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("returned_statement_sum", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("duration_ms_sum", sa.Numeric(16, 3), nullable=False, server_default="0"),
        sa.Column("duration_ms_max", sa.Numeric(12, 3), nullable=False, server_default="0"),
        sa.UniqueConstraint(
            "day",
            "interface",
            "operation_name",
            "actor_key",
            "access_class",
            "outcome",
            name="uq_usage_daily_aggregate_bucket",
        ),
    )
    op.create_index("ix_usage_daily_aggregate_day", "usage_daily_aggregate", ["day"])


def downgrade() -> None:
    op.drop_index("ix_usage_daily_aggregate_day", table_name="usage_daily_aggregate")
    op.drop_table("usage_daily_aggregate")
    op.drop_index(
        "ix_consumer_request_event_explicit_entity_id",
        table_name="consumer_request_event",
    )
    op.drop_index("ix_consumer_request_event_actor_key", table_name="consumer_request_event")
    op.drop_index(
        "ix_consumer_request_event_operation_name",
        table_name="consumer_request_event",
    )
    op.drop_index("ix_consumer_request_event_occurred_at", table_name="consumer_request_event")
    op.drop_table("consumer_request_event")
