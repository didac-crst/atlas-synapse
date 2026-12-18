"""execution_plan control-plane table (Milestone I)

Revision ID: d5e6f7a8b9c0
Revises: c2d3e4f5a6b7
Create Date: 2026-12-18 18:00:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "d5e6f7a8b9c0"
down_revision: str | Sequence[str] | None = "c2d3e4f5a6b7"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATUSES = (
    "preparing",
    "blocked",
    "ready",
    "committing",
    "committed",
    "stale",
    "failed",
    "discarded",
)
_EXECUTION_MODES = ("sync", "async")
_COMMIT_POLICIES = ("explicit", "auto")


def upgrade() -> None:
    op.create_table(
        "execution_plan",
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("request_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("idempotency_key", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("execution_mode", sa.String(length=16), nullable=False),
        sa.Column("commit_policy", sa.String(length=16), nullable=False),
        sa.Column(
            "intent_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "ops_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "assumptions_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("assumption_hash", sa.Text(), nullable=True),
        sa.Column(
            "client_id_map_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "blockers_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "result_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("error_code", sa.Text(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("committed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "status IN (" + ", ".join(repr(s) for s in _STATUSES) + ")",
            name="status",
        ),
        sa.CheckConstraint(
            "execution_mode IN (" + ", ".join(repr(s) for s in _EXECUTION_MODES) + ")",
            name="execution_mode",
        ),
        sa.CheckConstraint(
            "commit_policy IN (" + ", ".join(repr(s) for s in _COMMIT_POLICIES) + ")",
            name="commit_policy",
        ),
        sa.ForeignKeyConstraint(["actor_id"], ["actor.id"]),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_execution_plan")),
        sa.UniqueConstraint(
            "actor_id",
            "idempotency_key",
            name="uq_execution_plan_actor_idempotency_key",
        ),
    )
    op.create_index("ix_execution_plan_status", "execution_plan", ["status"], unique=False)
    op.create_index("ix_execution_plan_actor_id", "execution_plan", ["actor_id"], unique=False)
    op.create_index(
        "ix_execution_plan_request_id", "execution_plan", ["request_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_execution_plan_request_id", table_name="execution_plan")
    op.drop_index("ix_execution_plan_actor_id", table_name="execution_plan")
    op.drop_index("ix_execution_plan_status", table_name="execution_plan")
    op.drop_table("execution_plan")
