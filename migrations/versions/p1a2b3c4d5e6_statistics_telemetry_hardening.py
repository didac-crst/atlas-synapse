"""Harden usage telemetry: retries, completeness counters, grant support.

Revision ID: p1a2b3c4d5e6
Revises: o1a2b3c4d5e6
Create Date: 2026-12-19 19:10:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "p1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "o1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "consumer_request_event",
        sa.Column("idempotency_key", sa.Text(), nullable=True),
    )
    op.add_column(
        "consumer_request_event",
        sa.Column(
            "attempt_kind",
            sa.String(length=16),
            nullable=False,
            server_default="first",
        ),
    )
    op.add_column(
        "consumer_request_event",
        sa.Column(
            "logical_write",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
    )
    op.create_check_constraint(
        "attempt_kind",
        "consumer_request_event",
        "attempt_kind IN ('first', 'retry')",
    )
    op.create_index(
        "ix_consumer_request_event_idempotency",
        "consumer_request_event",
        ["actor_key", "operation_name", "idempotency_key"],
    )
    op.add_column(
        "usage_daily_aggregate",
        sa.Column("logical_write_count", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column(
        "usage_daily_aggregate",
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
    )

    op.create_table(
        "usage_telemetry_status",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("recorded_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("dropped_count", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("last_recorded_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_dropped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_maintenance_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("id = 1", name="singleton"),
    )
    op.execute(
        sa.text(
            "INSERT INTO usage_telemetry_status (id, recorded_count, dropped_count) "
            "VALUES (1, 0, 0)"
        )
    )

    # Explicit ChatGPT grant. Does not expand knowledge.read.
    op.execute(
        sa.text(
            """
            UPDATE actor
            SET capabilities = capabilities || CAST(:caps AS jsonb)
            WHERE name = 'chatgpt'
              AND NOT (capabilities @> CAST(:caps AS jsonb))
            """
        ).bindparams(
            caps='["statistics.knowledge.read","statistics.usage.read","statistics.operations.read"]'
        )
    )
    _ = postgresql


def downgrade() -> None:
    op.execute(
        sa.text(
            """
            UPDATE actor
            SET capabilities = (
                SELECT COALESCE(jsonb_agg(value), '[]'::jsonb)
                FROM jsonb_array_elements_text(capabilities) AS value
                WHERE value NOT IN (
                    'statistics.knowledge.read',
                    'statistics.usage.read',
                    'statistics.operations.read'
                )
            )
            WHERE name = 'chatgpt'
            """
        )
    )
    op.drop_table("usage_telemetry_status")
    op.drop_column("usage_daily_aggregate", "retry_count")
    op.drop_column("usage_daily_aggregate", "logical_write_count")
    op.drop_index("ix_consumer_request_event_idempotency", table_name="consumer_request_event")
    op.drop_constraint("attempt_kind", "consumer_request_event", type_="check")
    op.drop_column("consumer_request_event", "logical_write")
    op.drop_column("consumer_request_event", "attempt_kind")
    op.drop_column("consumer_request_event", "idempotency_key")
