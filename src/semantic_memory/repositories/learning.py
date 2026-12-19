"""Learning domain persistence helpers."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from semantic_memory.models.learning import (
    LearningAssessment,
    LearningAssessmentResult,
    LearningEnrollment,
    LearningItem,
    LearningScope,
    LearningScopeNode,
)
from semantic_memory.services.learning.mastery import EvidencePoint
from semantic_memory.services.learning.mastery_shadow import ShadowEvidence


class LearningRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def lock_scope(self, scope_id: uuid.UUID) -> LearningScope | None:
        return self._session.scalar(
            select(LearningScope)
            .where(LearningScope.id == scope_id)
            .with_for_update()
        )

    def get_scope(self, scope_id: uuid.UUID) -> LearningScope | None:
        return self._session.get(LearningScope, scope_id)

    def get_scope_by_curriculum_version(
        self, curriculum_entity_id: uuid.UUID, version: str
    ) -> LearningScope | None:
        return self._session.scalar(
            select(LearningScope).where(
                LearningScope.curriculum_entity_id == curriculum_entity_id,
                LearningScope.version == version,
            )
        )

    def list_scopes(
        self, *, curriculum_entity_id: uuid.UUID | None = None
    ) -> list[LearningScope]:
        stmt = select(LearningScope).order_by(LearningScope.created_at.desc())
        if curriculum_entity_id is not None:
            stmt = stmt.where(LearningScope.curriculum_entity_id == curriculum_entity_id)
        return list(self._session.scalars(stmt).all())

    def list_nodes(self, scope_id: uuid.UUID) -> list[LearningScopeNode]:
        return list(
            self._session.scalars(
                select(LearningScopeNode)
                .where(LearningScopeNode.scope_id == scope_id)
                .order_by(LearningScopeNode.sort_order, LearningScopeNode.id)
            ).all()
        )

    def get_node(self, node_id: uuid.UUID) -> LearningScopeNode | None:
        return self._session.get(LearningScopeNode, node_id)

    def get_enrollment(self, enrollment_id: uuid.UUID) -> LearningEnrollment | None:
        return self._session.get(LearningEnrollment, enrollment_id)

    def get_enrollment_for_scope(
        self, *, learner_entity_id: uuid.UUID, scope_id: uuid.UUID
    ) -> LearningEnrollment | None:
        return self._session.scalar(
            select(LearningEnrollment).where(
                LearningEnrollment.learner_entity_id == learner_entity_id,
                LearningEnrollment.scope_id == scope_id,
            )
        )

    def list_enrollments(
        self, *, learner_entity_id: uuid.UUID
    ) -> list[LearningEnrollment]:
        return list(
            self._session.scalars(
                select(LearningEnrollment)
                .where(LearningEnrollment.learner_entity_id == learner_entity_id)
                .order_by(LearningEnrollment.created_at.desc())
            ).all()
        )

    def find_active_enrollment_for_curriculum(
        self, *, learner_entity_id: uuid.UUID, curriculum_entity_id: uuid.UUID
    ) -> LearningEnrollment | None:
        return self._session.scalar(
            select(LearningEnrollment)
            .join(LearningScope, LearningScope.id == LearningEnrollment.scope_id)
            .where(
                LearningEnrollment.learner_entity_id == learner_entity_id,
                LearningEnrollment.status == "active",
                LearningScope.curriculum_entity_id == curriculum_entity_id,
            )
        )

    def get_item(self, item_id: uuid.UUID) -> LearningItem | None:
        return self._session.get(LearningItem, item_id)

    def get_item_for_target(
        self, *, learner_entity_id: uuid.UUID, target_entity_id: uuid.UUID
    ) -> LearningItem | None:
        return self._session.scalar(
            select(LearningItem).where(
                LearningItem.learner_entity_id == learner_entity_id,
                LearningItem.target_entity_id == target_entity_id,
            )
        )

    def lock_item(self, item_id: uuid.UUID) -> LearningItem | None:
        return self._session.scalar(
            select(LearningItem).where(LearningItem.id == item_id).with_for_update()
        )

    def list_items(self, *, learner_entity_id: uuid.UUID) -> list[LearningItem]:
        return list(
            self._session.scalars(
                select(LearningItem)
                .where(LearningItem.learner_entity_id == learner_entity_id)
                .order_by(LearningItem.updated_at.desc())
            ).all()
        )

    def get_assessment(self, assessment_id: uuid.UUID) -> LearningAssessment | None:
        return self._session.get(LearningAssessment, assessment_id)

    def get_result(self, result_id: uuid.UUID) -> LearningAssessmentResult | None:
        return self._session.get(LearningAssessmentResult, result_id)

    def list_assessments(
        self, *, learner_entity_id: uuid.UUID, limit: int = 100
    ) -> list[LearningAssessment]:
        return list(
            self._session.scalars(
                select(LearningAssessment)
                .where(LearningAssessment.learner_entity_id == learner_entity_id)
                .order_by(LearningAssessment.assessed_at.desc())
                .limit(limit)
            ).all()
        )

    def list_results_for_assessment(
        self, assessment_id: uuid.UUID
    ) -> list[LearningAssessmentResult]:
        return list(
            self._session.scalars(
                select(LearningAssessmentResult)
                .where(LearningAssessmentResult.assessment_id == assessment_id)
                .order_by(LearningAssessmentResult.id)
            ).all()
        )

    def list_results_for_item(self, learning_item_id: uuid.UUID) -> list[LearningAssessmentResult]:
        return list(
            self._session.scalars(
                select(LearningAssessmentResult).where(
                    LearningAssessmentResult.learning_item_id == learning_item_id
                )
            ).all()
        )

    def evidence_points_for_item(self, learning_item_id: uuid.UUID) -> list[EvidencePoint]:
        rows = self._session.execute(
            select(
                LearningAssessmentResult.id,
                LearningAssessmentResult.assessment_id,
                LearningAssessment.assessed_at,
                LearningAssessment.recorded_at,
                LearningAssessmentResult.score,
                LearningAssessmentResult.supersedes_result_id,
            )
            .join(
                LearningAssessment,
                LearningAssessment.id == LearningAssessmentResult.assessment_id,
            )
            .where(LearningAssessmentResult.learning_item_id == learning_item_id)
        ).all()
        return [
            EvidencePoint(
                result_id=row.id,
                assessment_id=row.assessment_id,
                assessed_at=row.assessed_at,
                recorded_at=row.recorded_at,
                score=row.score,
                supersedes_result_id=row.supersedes_result_id,
            )
            for row in rows
        ]

    def shadow_evidence_for_item(self, learning_item_id: uuid.UUID) -> list[ShadowEvidence]:
        rows = self._session.execute(
            select(
                LearningAssessmentResult.id,
                LearningAssessmentResult.assessment_id,
                LearningAssessmentResult.learning_item_id,
                LearningItem.target_entity_id,
                LearningAssessment.assessed_at,
                LearningAssessment.recorded_at,
                LearningAssessmentResult.score,
                LearningAssessmentResult.supersedes_result_id,
                LearningAssessmentResult.difficulty,
                LearningAssessmentResult.competence_level,
                LearningAssessmentResult.evidence,
                LearningAssessment.evidence.label("assessment_evidence"),
                LearningAssessment.assessment_method,
            )
            .join(
                LearningAssessment,
                LearningAssessment.id == LearningAssessmentResult.assessment_id,
            )
            .join(LearningItem, LearningItem.id == LearningAssessmentResult.learning_item_id)
            .where(LearningAssessmentResult.learning_item_id == learning_item_id)
        ).all()
        return [
            ShadowEvidence(
                result_id=row.id,
                assessment_id=row.assessment_id,
                learning_item_id=row.learning_item_id,
                target_entity_id=row.target_entity_id,
                assessed_at=row.assessed_at,
                recorded_at=row.recorded_at,
                score=row.score,
                supersedes_result_id=row.supersedes_result_id,
                difficulty=row.difficulty,
                competence_level=row.competence_level,
                result_evidence=dict(row.evidence or {}),
                assessment_evidence=dict(row.assessment_evidence or {}),
                assessment_method=row.assessment_method,
            )
            for row in rows
        ]

    def successor_for(self, result_id: uuid.UUID) -> LearningAssessmentResult | None:
        return self._session.scalar(
            select(LearningAssessmentResult).where(
                LearningAssessmentResult.supersedes_result_id == result_id
            )
        )

    def upsert_scope_row(
        self,
        *,
        scope_id: uuid.UUID,
        curriculum_entity_id: uuid.UUID,
        version: str,
        publication_status: str,
        readiness_policy_version: str,
        duplicate_weight_mode: str = "sum",
        source_id: uuid.UUID | None = None,
        published_at: datetime | None = None,
        curriculum_coverage: str = "partial",
    ) -> LearningScope:
        row = self.get_scope(scope_id)
        if row is None:
            row = LearningScope(
                id=scope_id,
                curriculum_entity_id=curriculum_entity_id,
                version=version,
                publication_status=publication_status,
                readiness_policy_version=readiness_policy_version,
                duplicate_weight_mode=duplicate_weight_mode,
                source_id=source_id,
                published_at=published_at,
                curriculum_coverage=curriculum_coverage,
            )
            self._session.add(row)
        else:
            row.curriculum_entity_id = curriculum_entity_id
            row.version = version
            row.publication_status = publication_status
            row.readiness_policy_version = readiness_policy_version
            row.duplicate_weight_mode = duplicate_weight_mode
            row.source_id = source_id
            row.published_at = published_at
            row.curriculum_coverage = curriculum_coverage
        self._session.flush()
        return row

    def upsert_node_row(self, *, payload: dict[str, Any]) -> LearningScopeNode:
        node_id = uuid.UUID(str(payload["id"]))
        row = self.get_node(node_id)
        if row is None:
            row = LearningScopeNode(id=node_id)
            self._session.add(row)
        row.scope_id = uuid.UUID(str(payload["scope_id"]))
        row.parent_node_id = (
            None
            if payload.get("parent_node_id") is None
            else uuid.UUID(str(payload["parent_node_id"]))
        )
        row.target_entity_id = (
            None
            if payload.get("target_entity_id") is None
            else uuid.UUID(str(payload["target_entity_id"]))
        )
        row.label = str(payload["label"])
        row.node_type = str(payload["node_type"])
        row.sort_order = int(payload.get("sort_order") or 0)
        row.weight = (
            None if payload.get("weight") is None else Decimal(str(payload["weight"]))
        )
        row.required_mastery = (
            None
            if payload.get("required_mastery") is None
            else Decimal(str(payload["required_mastery"]))
        )
        row.mandatory = bool(payload.get("mandatory") or False)
        row.required_assessment_level = payload.get("required_assessment_level")
        self._session.flush()
        return row

    def bump_scope_updated_at(self, scope_id: uuid.UUID) -> None:
        self._session.execute(
            text(
                "UPDATE learning_scope SET updated_at = now() WHERE id = :id"
            ),
            {"id": scope_id},
        )
