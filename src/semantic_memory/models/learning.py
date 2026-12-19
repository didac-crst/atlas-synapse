"""Functional Learning domain ORM (Milestone L / ADR-014)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from semantic_memory.models.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class LearningScope(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "learning_scope"
    __table_args__ = (
        CheckConstraint(
            "publication_status IN ('draft', 'published', 'retired')",
            name="publication_status",
        ),
        CheckConstraint(
            "curriculum_coverage IN ('partial', 'complete')",
            name="curriculum_coverage",
        ),
        UniqueConstraint("curriculum_entity_id", "version", name="curriculum_version"),
        Index("ix_learning_scope_curriculum_entity_id", "curriculum_entity_id"),
        Index("ix_learning_scope_publication_status", "publication_status"),
    )

    curriculum_entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entity.id", ondelete="RESTRICT"), nullable=False
    )
    version: Mapped[str] = mapped_column(Text, nullable=False)
    publication_status: Mapped[str] = mapped_column(String(32), nullable=False, default="draft")
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source.id", ondelete="SET NULL")
    )
    readiness_policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    curriculum_coverage: Mapped[str] = mapped_column(
        String(16), nullable=False, default="partial", server_default="partial"
    )
    duplicate_weight_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, default="sum", server_default="sum"
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LearningScopeNode(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "learning_scope_node"
    __table_args__ = (
        CheckConstraint("node_type IN ('group', 'target')", name="node_type"),
        CheckConstraint(
            "(node_type <> 'target') OR (target_entity_id IS NOT NULL)",
            name="target_requires_entity",
        ),
        CheckConstraint(
            "required_mastery IS NULL OR (required_mastery >= 0 AND required_mastery <= 1)",
            name="required_mastery",
        ),
        Index(
            "ix_learning_scope_node_scope_parent_sort",
            "scope_id",
            "parent_node_id",
            "sort_order",
        ),
        Index("ix_learning_scope_node_target_entity_id", "target_entity_id"),
    )

    scope_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("learning_scope.id", ondelete="CASCADE"), nullable=False
    )
    parent_node_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("learning_scope_node.id", ondelete="RESTRICT")
    )
    target_entity_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entity.id", ondelete="RESTRICT")
    )
    label: Mapped[str] = mapped_column(Text, nullable=False)
    node_type: Mapped[str] = mapped_column(String(32), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    weight: Mapped[Decimal | None] = mapped_column(Numeric(8, 4))
    required_mastery: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    mandatory: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    required_assessment_level: Mapped[str | None] = mapped_column(Text)


class LearningEnrollment(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "learning_enrollment"
    __table_args__ = (
        CheckConstraint(
            "status IN ('active', 'paused', 'completed', 'abandoned')",
            name="status",
        ),
        UniqueConstraint("learner_entity_id", "scope_id", name="learner_scope"),
        Index("ix_learning_enrollment_learner_status", "learner_entity_id", "status"),
    )

    learner_entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entity.id", ondelete="RESTRICT"), nullable=False
    )
    scope_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("learning_scope.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    priority: Mapped[int | None] = mapped_column(Integer)
    readiness_policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    target_completion_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LearningItem(Base, UUIDPrimaryKeyMixin, TimestampMixin):
    __tablename__ = "learning_item"
    __table_args__ = (
        CheckConstraint(
            "current_mastery IS NULL OR (current_mastery >= 0 AND current_mastery <= 1)",
            name="mastery_bounds",
        ),
        UniqueConstraint("learner_entity_id", "target_entity_id", name="learner_target"),
        Index("ix_learning_item_learner_next_review", "learner_entity_id", "next_review_at"),
        Index("ix_learning_item_target_entity_id", "target_entity_id"),
    )

    learner_entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entity.id", ondelete="RESTRICT"), nullable=False
    )
    target_entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entity.id", ondelete="RESTRICT"), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    priority: Mapped[int | None] = mapped_column(Integer)
    current_mastery: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    mastery_policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    last_assessed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    next_review_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class LearningAssessment(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "learning_assessment"
    __table_args__ = (
        Index("ix_learning_assessment_learner_assessed", "learner_entity_id", "assessed_at"),
    )

    learner_entity_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("entity.id", ondelete="RESTRICT"), nullable=False
    )
    evaluator_actor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("actor.id", ondelete="RESTRICT"), nullable=False
    )
    recorded_by_actor_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("actor.id", ondelete="RESTRICT"), nullable=False
    )
    assessed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=text("now()")
    )
    assessment_method: Mapped[str] = mapped_column(Text, nullable=False)
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    evaluation_policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    source_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source.id", ondelete="SET NULL")
    )


class LearningAssessmentResult(Base, UUIDPrimaryKeyMixin):
    __tablename__ = "learning_assessment_result"
    __table_args__ = (
        CheckConstraint(
            "score IS NULL OR (score >= 0 AND score <= 1)",
            name="score",
        ),
        CheckConstraint(
            "mastery_after IS NULL OR (mastery_after >= 0 AND mastery_after <= 1)",
            name="mastery_after",
        ),
        CheckConstraint(
            "mastery_policy_provenance IN ('captured', 'backfilled')",
            name="mastery_policy_provenance",
        ),
        Index("ix_learning_assessment_result_item", "learning_item_id"),
        Index("ix_learning_assessment_result_assessment", "assessment_id"),
    )

    assessment_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("learning_assessment.id", ondelete="RESTRICT"),
        nullable=False,
    )
    learning_item_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("learning_item.id", ondelete="RESTRICT"), nullable=False
    )
    score: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    difficulty: Mapped[str | None] = mapped_column(Text)
    competence_level: Mapped[str | None] = mapped_column(Text)
    mastery_after: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    mastery_policy_version: Mapped[str] = mapped_column(Text, nullable=False)
    mastery_policy_provenance: Mapped[str] = mapped_column(
        String(16), nullable=False, default="captured", server_default="captured"
    )
    feedback: Mapped[str | None] = mapped_column(Text)
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    supersedes_result_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("learning_assessment_result.id", ondelete="RESTRICT"),
    )
