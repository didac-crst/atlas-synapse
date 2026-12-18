"""operations worker lease fields and notification inbox (Milestone J)

Revision ID: e8f9a0b1c2d3
Revises: d5e6f7a8b9c0
Create Date: 2026-12-18 19:30:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "e8f9a0b1c2d3"
down_revision: str | Sequence[str] | None = "d5e6f7a8b9c0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_STATUSES = (
    "accepted",
    "preparing",
    "blocked",
    "ready",
    "committing",
    "committed",
    "stale",
    "failed",
    "discarded",
)
_KINDS = (
    "plan_committed",
    "plan_failed",
    "plan_stale",
    "plan_blocked",
    "plan_unauthorized",
)


def upgrade() -> None:
    op.drop_constraint("status", "execution_plan", type_="check")
    op.create_check_constraint(
        "status",
        "execution_plan",
        "status IN (" + ", ".join(repr(s) for s in _STATUSES) + ")",
    )
    op.add_column(
        "execution_plan",
        sa.Column("recipient_actor_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column("execution_plan", sa.Column("lease_owner", sa.Text(), nullable=True))
    op.add_column(
        "execution_plan",
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "execution_plan",
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "execution_plan",
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_execution_plan_recipient_actor_id_actor",
        "execution_plan",
        "actor",
        ["recipient_actor_id"],
        ["id"],
    )
    op.create_index(
        "ix_execution_plan_lease_expires_at",
        "execution_plan",
        ["lease_expires_at"],
        unique=False,
    )
    op.create_index(
        "ix_execution_plan_recipient_actor_id",
        "execution_plan",
        ["recipient_actor_id"],
        unique=False,
    )

    op.create_table(
        "notification",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("recipient_actor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("initiated_by_actor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("acknowledged_by_actor_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("kind", sa.String(length=64), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("plan_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "payload_json",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "kind IN (" + ", ".join(repr(k) for k in _KINDS) + ")",
            name="kind",
        ),
        sa.ForeignKeyConstraint(["recipient_actor_id"], ["actor.id"]),
        sa.ForeignKeyConstraint(["initiated_by_actor_id"], ["actor.id"]),
        sa.ForeignKeyConstraint(["acknowledged_by_actor_id"], ["actor.id"]),
        sa.ForeignKeyConstraint(["plan_id"], ["execution_plan.id"]),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_notification")),
    )
    op.create_index(
        "ix_notification_recipient_created",
        "notification",
        ["recipient_actor_id", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_notification_recipient_unread",
        "notification",
        ["recipient_actor_id", "acknowledged_at"],
        unique=False,
    )
    op.create_index("ix_notification_plan_id", "notification", ["plan_id"], unique=False)
    op.create_index(
        "ix_notification_initiated_by",
        "notification",
        ["initiated_by_actor_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index("ix_notification_initiated_by", table_name="notification")
    op.drop_index("ix_notification_plan_id", table_name="notification")
    op.drop_index("ix_notification_recipient_unread", table_name="notification")
    op.drop_index("ix_notification_recipient_created", table_name="notification")
    op.drop_table("notification")

    op.drop_index("ix_execution_plan_recipient_actor_id", table_name="execution_plan")
    op.drop_index("ix_execution_plan_lease_expires_at", table_name="execution_plan")
    op.drop_constraint(
        "fk_execution_plan_recipient_actor_id_actor", "execution_plan", type_="foreignkey"
    )
    op.drop_column("execution_plan", "accepted_at")
    op.drop_column("execution_plan", "attempt_count")
    op.drop_column("execution_plan", "lease_expires_at")
    op.drop_column("execution_plan", "lease_owner")
    op.drop_column("execution_plan", "recipient_actor_id")
    op.drop_constraint("status", "execution_plan", type_="check")
    op.create_check_constraint(
        "status",
        "execution_plan",
        "status IN ("
        + ", ".join(
            repr(s)
            for s in (
                "preparing",
                "blocked",
                "ready",
                "committing",
                "committed",
                "stale",
                "failed",
                "discarded",
            )
        )
        + ")",
    )
