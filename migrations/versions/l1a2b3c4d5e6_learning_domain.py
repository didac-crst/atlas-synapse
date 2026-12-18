"""learning six-table functional domain (Milestone L)

Revision ID: l1a2b3c4d5e6
Revises: k1a2b3c4d5e6
Create Date: 2026-12-18 22:20:00.000000
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "l1a2b3c4d5e6"
down_revision: str | Sequence[str] | None = "k1a2b3c4d5e6"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "learning_scope",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("curriculum_entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("version", sa.Text(), nullable=False),
        sa.Column("publication_status", sa.String(length=32), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("readiness_policy_version", sa.Text(), nullable=False),
        sa.Column("duplicate_weight_mode", sa.String(length=16), server_default="sum", nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "publication_status IN ('draft', 'published', 'retired')",
            name="ck_learning_scope_publication_status",
        ),
        sa.ForeignKeyConstraint(["curriculum_entity_id"], ["entity.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["source_id"], ["source.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_learning_scope"),
        sa.UniqueConstraint(
            "curriculum_entity_id", "version", name="uq_learning_scope_curriculum_version"
        ),
    )
    op.create_index("ix_learning_scope_curriculum_entity_id", "learning_scope", ["curriculum_entity_id"])
    op.create_index("ix_learning_scope_publication_status", "learning_scope", ["publication_status"])

    op.create_table(
        "learning_scope_node",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scope_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("parent_node_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("target_entity_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("label", sa.Text(), nullable=False),
        sa.Column("node_type", sa.String(length=32), nullable=False),
        sa.Column("sort_order", sa.Integer(), server_default="0", nullable=False),
        sa.Column("weight", sa.Numeric(8, 4), nullable=True),
        sa.Column("required_mastery", sa.Numeric(5, 4), nullable=True),
        sa.Column("mandatory", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("required_assessment_level", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "node_type IN ('group', 'target')",
            name="ck_learning_scope_node_type",
        ),
        sa.CheckConstraint(
            "(node_type <> 'target') OR (target_entity_id IS NOT NULL)",
            name="ck_learning_scope_node_target_requires_entity",
        ),
        sa.CheckConstraint(
            "required_mastery IS NULL OR (required_mastery >= 0 AND required_mastery <= 1)",
            name="ck_learning_scope_node_required_mastery",
        ),
        sa.ForeignKeyConstraint(["scope_id"], ["learning_scope.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["parent_node_id"], ["learning_scope_node.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(["target_entity_id"], ["entity.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_learning_scope_node"),
    )
    op.create_index(
        "ix_learning_scope_node_scope_parent_sort",
        "learning_scope_node",
        ["scope_id", "parent_node_id", "sort_order"],
    )
    op.create_index(
        "ix_learning_scope_node_target_entity_id",
        "learning_scope_node",
        ["target_entity_id"],
    )

    op.create_table(
        "learning_enrollment",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("learner_entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("scope_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=True),
        sa.Column("readiness_policy_version", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("target_completion_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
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
            "status IN ('active', 'paused', 'completed', 'abandoned')",
            name="ck_learning_enrollment_status",
        ),
        sa.ForeignKeyConstraint(["learner_entity_id"], ["entity.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["scope_id"], ["learning_scope.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_learning_enrollment"),
        sa.UniqueConstraint(
            "learner_entity_id", "scope_id", name="uq_learning_enrollment_learner_scope"
        ),
    )
    op.create_index(
        "ix_learning_enrollment_learner_status",
        "learning_enrollment",
        ["learner_entity_id", "status"],
    )

    op.create_table(
        "learning_item",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("learner_entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("target_entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("status", sa.String(length=32), server_default="active", nullable=False),
        sa.Column("priority", sa.Integer(), nullable=True),
        sa.Column("current_mastery", sa.Numeric(5, 4), nullable=True),
        sa.Column("mastery_policy_version", sa.Text(), nullable=False),
        sa.Column("last_assessed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_review_at", sa.DateTime(timezone=True), nullable=True),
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
            "current_mastery IS NULL OR (current_mastery >= 0 AND current_mastery <= 1)",
            name="ck_learning_item_mastery_bounds",
        ),
        sa.ForeignKeyConstraint(["learner_entity_id"], ["entity.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["target_entity_id"], ["entity.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id", name="pk_learning_item"),
        sa.UniqueConstraint(
            "learner_entity_id",
            "target_entity_id",
            name="uq_learning_item_learner_target",
        ),
    )
    op.create_index(
        "ix_learning_item_learner_next_review",
        "learning_item",
        ["learner_entity_id", "next_review_at"],
    )
    op.create_index("ix_learning_item_target_entity_id", "learning_item", ["target_entity_id"])

    op.create_table(
        "learning_assessment",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("learner_entity_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("evaluator_actor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("recorded_by_actor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("assessed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "recorded_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("assessment_method", sa.Text(), nullable=False),
        sa.Column(
            "evidence",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("evaluation_policy_version", sa.Text(), nullable=False),
        sa.Column("source_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.ForeignKeyConstraint(["learner_entity_id"], ["entity.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["evaluator_actor_id"], ["actor.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["recorded_by_actor_id"], ["actor.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["source_id"], ["source.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name="pk_learning_assessment"),
    )
    op.create_index(
        "ix_learning_assessment_learner_assessed",
        "learning_assessment",
        ["learner_entity_id", "assessed_at"],
    )

    op.create_table(
        "learning_assessment_result",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("assessment_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("learning_item_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("score", sa.Numeric(5, 4), nullable=True),
        sa.Column("difficulty", sa.Text(), nullable=True),
        sa.Column("competence_level", sa.Text(), nullable=True),
        sa.Column("mastery_after", sa.Numeric(5, 4), nullable=True),
        sa.Column("feedback", sa.Text(), nullable=True),
        sa.Column(
            "evidence",
            postgresql.JSONB(),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("supersedes_result_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.CheckConstraint(
            "score IS NULL OR (score >= 0 AND score <= 1)",
            name="ck_learning_assessment_result_score",
        ),
        sa.CheckConstraint(
            "mastery_after IS NULL OR (mastery_after >= 0 AND mastery_after <= 1)",
            name="ck_learning_assessment_result_mastery_after",
        ),
        sa.ForeignKeyConstraint(
            ["assessment_id"], ["learning_assessment.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["learning_item_id"], ["learning_item.id"], ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["supersedes_result_id"],
            ["learning_assessment_result.id"],
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_learning_assessment_result"),
    )
    op.create_index(
        "ix_learning_assessment_result_item",
        "learning_assessment_result",
        ["learning_item_id"],
    )
    op.create_index(
        "ix_learning_assessment_result_assessment",
        "learning_assessment_result",
        ["assessment_id"],
    )
    # At most one active correction successor per superseded result.
    op.create_index(
        "uq_learning_assessment_result_supersedes",
        "learning_assessment_result",
        ["supersedes_result_id"],
        unique=True,
        postgresql_where=sa.text("supersedes_result_id IS NOT NULL"),
    )


def downgrade() -> None:
    op.drop_table("learning_assessment_result")
    op.drop_table("learning_assessment")
    op.drop_table("learning_item")
    op.drop_table("learning_enrollment")
    op.drop_table("learning_scope_node")
    op.drop_table("learning_scope")
