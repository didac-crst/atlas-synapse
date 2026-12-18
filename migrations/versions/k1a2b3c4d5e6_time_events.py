"""time_event functional domain (Milestone K)

Revision ID: k1a2b3c4d5e6
Revises: e8f9a0b1c2d3
Create Date: 2026-12-18 21:40:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "k1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "e8f9a0b1c2d3"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "time_event",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("precision", sa.String(length=16), nullable=False),
        sa.Column("start_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("occurrence", postgresql.TSTZRANGE(), nullable=False),
        sa.Column("created_by_actor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("updated_by_actor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=True),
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
            "precision IN ('year', 'month', 'day', 'datetime')",
            name="ck_time_event_precision",
        ),
        sa.CheckConstraint("start_at < end_at", name="ck_time_event_half_open_bounds"),
        sa.ForeignKeyConstraint(["created_by_actor_id"], ["actor.id"]),
        sa.ForeignKeyConstraint(["updated_by_actor_id"], ["actor.id"]),
        sa.ForeignKeyConstraint(["source_id"], ["source.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_time_event"),
    )
    op.create_index(
        "ix_time_event_occurrence",
        "time_event",
        ["occurrence"],
        unique=False,
        postgresql_using="gist",
    )
    op.create_index("ix_time_event_start_at", "time_event", ["start_at"], unique=False)
    op.create_index(
        "ix_time_event_created_by_actor_id",
        "time_event",
        ["created_by_actor_id"],
        unique=False,
    )
    op.create_index("ix_time_event_source_id", "time_event", ["source_id"], unique=False)

    op.create_table(
        "time_event_entity",
        sa.Column("time_event_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["time_event_id"], ["time_event.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["entity_id"], ["entity.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("time_event_id", "entity_id", name="pk_time_event_entity"),
    )
    op.create_index(
        "ix_time_event_entity_entity_id",
        "time_event_entity",
        ["entity_id"],
        unique=False,
    )

    # Deferred: every surviving time_event must have ≥1 association at commit.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION time_event_require_min_association()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        DECLARE
          orphan_id uuid;
        BEGIN
          SELECT te.id INTO orphan_id
          FROM time_event te
          WHERE NOT EXISTS (
            SELECT 1 FROM time_event_entity tee WHERE tee.time_event_id = te.id
          )
          LIMIT 1;
          IF orphan_id IS NOT NULL THEN
            RAISE EXCEPTION
              'time_event % has no entity associations (min cardinality 1)',
              orphan_id
              USING ERRCODE = 'check_violation';
          END IF;
          RETURN NULL;
        END;
        $$;
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER time_event_min_association_ins
        AFTER INSERT ON time_event
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW
        EXECUTE FUNCTION time_event_require_min_association();
        """
    )
    op.execute(
        """
        CREATE CONSTRAINT TRIGGER time_event_entity_min_association_del
        AFTER DELETE ON time_event_entity
        DEFERRABLE INITIALLY DEFERRED
        FOR EACH ROW
        EXECUTE FUNCTION time_event_require_min_association();
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS time_event_entity_min_association_del ON time_event_entity")
    op.execute("DROP TRIGGER IF EXISTS time_event_min_association_ins ON time_event")
    op.execute("DROP FUNCTION IF EXISTS time_event_require_min_association()")
    op.drop_index("ix_time_event_entity_entity_id", table_name="time_event_entity")
    op.drop_table("time_event_entity")
    op.drop_index("ix_time_event_source_id", table_name="time_event")
    op.drop_index("ix_time_event_created_by_actor_id", table_name="time_event")
    op.drop_index("ix_time_event_start_at", table_name="time_event")
    op.drop_index("ix_time_event_occurrence", table_name="time_event")
    op.drop_table("time_event")
