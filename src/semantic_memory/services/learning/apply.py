"""Decision-free commit applicator for LEARNING_APPLY payloads."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models.learning import (
    LearningAssessment,
    LearningAssessmentResult,
    LearningEnrollment,
    LearningItem,
)
from semantic_memory.repositories.learning import LearningRepository


class LearningApplyEngine:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._repo = LearningRepository(session)

    def apply(self, payload: dict[str, Any]) -> dict[str, Any]:
        ids: dict[str, list[str]] = {
            "scope_ids": [],
            "node_ids": [],
            "enrollment_ids": [],
            "item_ids": [],
            "assessment_ids": [],
            "result_ids": [],
        }
        actions = list(payload.get("actions") or [])
        # Lock existing items in deterministic id order to avoid concurrent deadlocks.
        lock_ids = sorted(
            {
                uuid.UUID(str(action["learning_item_id"]))
                for action in actions
                if action.get("type") == "set_item_mastery"
                and action.get("learning_item_id")
            },
            key=str,
        )
        for item_id in lock_ids:
            self._repo.lock_item(item_id)

        for action in actions:
            action_type = str(action["type"])
            if action_type == "upsert_scope":
                row = self._repo.upsert_scope_row(**_scope_kwargs(action["row"]))
                ids["scope_ids"].append(str(row.id))
            elif action_type == "upsert_node":
                row = self._repo.upsert_node_row(payload=action["row"])
                ids["node_ids"].append(str(row.id))
                self._repo.bump_scope_updated_at(row.scope_id)
            elif action_type == "publish_scope":
                scope = self._repo.lock_scope(uuid.UUID(str(action["scope_id"])))
                if scope is None:
                    raise ValidationFailedError(
                        "Learning scope missing at commit",
                        details={"scope_id": str(action["scope_id"])},
                    )
                scope.publication_status = "published"
                scope.published_at = datetime.fromisoformat(str(action["published_at"]))
                ids["scope_ids"].append(str(scope.id))
            elif action_type == "upsert_enrollment":
                row = self._upsert_enrollment(action["row"])
                ids["enrollment_ids"].append(str(row.id))
            elif action_type == "close_enrollment":
                enrollment = self._session.get(
                    LearningEnrollment, uuid.UUID(str(action["enrollment_id"]))
                )
                if enrollment is None:
                    raise ValidationFailedError(
                        "Enrollment missing at commit",
                        details={"enrollment_id": str(action["enrollment_id"])},
                    )
                enrollment.status = str(action["status"])
                if action.get("completed_at") is not None:
                    enrollment.completed_at = datetime.fromisoformat(
                        str(action["completed_at"])
                    )
                ids["enrollment_ids"].append(str(enrollment.id))
            elif action_type == "upsert_item":
                row = self._upsert_item(action["row"])
                ids["item_ids"].append(str(row.id))
            elif action_type == "set_item_mastery":
                item = self._repo.lock_item(uuid.UUID(str(action["learning_item_id"])))
                if item is None:
                    raise ValidationFailedError(
                        "Learning item missing at commit",
                        details={"learning_item_id": str(action["learning_item_id"])},
                    )
                item.current_mastery = (
                    None
                    if action.get("current_mastery") is None
                    else Decimal(str(action["current_mastery"]))
                )
                if action.get("last_assessed_at") is not None:
                    item.last_assessed_at = datetime.fromisoformat(
                        str(action["last_assessed_at"])
                    )
                if action.get("next_review_at") is not None:
                    item.next_review_at = datetime.fromisoformat(
                        str(action["next_review_at"])
                    )
                ids["item_ids"].append(str(item.id))
            elif action_type == "insert_assessment":
                row = self._insert_assessment(action["row"])
                ids["assessment_ids"].append(str(row.id))
            elif action_type == "insert_result":
                row = self._insert_result(action["row"])
                ids["result_ids"].append(str(row.id))
            else:
                raise ValidationFailedError(
                    f"Unknown learning action: {action_type}",
                    details={"type": action_type},
                )
        self._session.flush()
        return ids

    def _upsert_enrollment(self, row: dict[str, Any]) -> LearningEnrollment:
        enrollment_id = uuid.UUID(str(row["id"]))
        existing = self._session.get(LearningEnrollment, enrollment_id)
        if existing is None:
            existing = LearningEnrollment(id=enrollment_id)
            self._session.add(existing)
        existing.learner_entity_id = uuid.UUID(str(row["learner_entity_id"]))
        existing.scope_id = uuid.UUID(str(row["scope_id"]))
        existing.status = str(row["status"])
        existing.priority = row.get("priority")
        existing.readiness_policy_version = str(row["readiness_policy_version"])
        if row.get("started_at") is not None:
            existing.started_at = datetime.fromisoformat(str(row["started_at"]))
        if row.get("completed_at") is not None:
            existing.completed_at = datetime.fromisoformat(str(row["completed_at"]))
        self._session.flush()
        return existing

    def _upsert_item(self, row: dict[str, Any]) -> LearningItem:
        item_id = uuid.UUID(str(row["id"]))
        existing = self._session.get(LearningItem, item_id)
        if existing is None:
            existing = LearningItem(id=item_id)
            self._session.add(existing)
        existing.learner_entity_id = uuid.UUID(str(row["learner_entity_id"]))
        existing.target_entity_id = uuid.UUID(str(row["target_entity_id"]))
        existing.status = str(row.get("status") or "active")
        existing.priority = row.get("priority")
        existing.mastery_policy_version = str(row["mastery_policy_version"])
        if "current_mastery" in row:
            existing.current_mastery = (
                None
                if row.get("current_mastery") is None
                else Decimal(str(row["current_mastery"]))
            )
        if row.get("last_assessed_at") is not None:
            existing.last_assessed_at = datetime.fromisoformat(str(row["last_assessed_at"]))
        if row.get("next_review_at") is not None:
            existing.next_review_at = datetime.fromisoformat(str(row["next_review_at"]))
        self._session.flush()
        return existing

    def _insert_assessment(self, row: dict[str, Any]) -> LearningAssessment:
        assessment = LearningAssessment(
            id=uuid.UUID(str(row["id"])),
            learner_entity_id=uuid.UUID(str(row["learner_entity_id"])),
            evaluator_actor_id=uuid.UUID(str(row["evaluator_actor_id"])),
            recorded_by_actor_id=uuid.UUID(str(row["recorded_by_actor_id"])),
            assessed_at=datetime.fromisoformat(str(row["assessed_at"])),
            recorded_at=datetime.fromisoformat(str(row["recorded_at"])),
            assessment_method=str(row["assessment_method"]),
            evidence=dict(row.get("evidence") or {}),
            evaluation_policy_version=str(row["evaluation_policy_version"]),
            source_id=(
                None if row.get("source_id") is None else uuid.UUID(str(row["source_id"]))
            ),
        )
        self._session.add(assessment)
        self._session.flush()
        return assessment

    def _insert_result(self, row: dict[str, Any]) -> LearningAssessmentResult:
        result = LearningAssessmentResult(
            id=uuid.UUID(str(row["id"])),
            assessment_id=uuid.UUID(str(row["assessment_id"])),
            learning_item_id=uuid.UUID(str(row["learning_item_id"])),
            score=None if row.get("score") is None else Decimal(str(row["score"])),
            difficulty=row.get("difficulty"),
            competence_level=row.get("competence_level"),
            mastery_after=(
                None
                if row.get("mastery_after") is None
                else Decimal(str(row["mastery_after"]))
            ),
            mastery_policy_version=str(row["mastery_policy_version"]),
            mastery_policy_provenance=str(
                row.get("mastery_policy_provenance") or "captured"
            ),
            feedback=row.get("feedback"),
            evidence=dict(row.get("evidence") or {}),
            supersedes_result_id=(
                None
                if row.get("supersedes_result_id") is None
                else uuid.UUID(str(row["supersedes_result_id"]))
            ),
        )
        self._session.add(result)
        self._session.flush()
        return result


def _scope_kwargs(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "scope_id": uuid.UUID(str(row["id"])),
        "curriculum_entity_id": uuid.UUID(str(row["curriculum_entity_id"])),
        "version": str(row["version"]),
        "publication_status": str(row["publication_status"]),
        "readiness_policy_version": str(row["readiness_policy_version"]),
        "curriculum_coverage": str(row.get("curriculum_coverage") or "partial"),
        "duplicate_weight_mode": str(row.get("duplicate_weight_mode") or "sum"),
        "source_id": (
            None if row.get("source_id") is None else uuid.UUID(str(row["source_id"]))
        ),
        "published_at": (
            None
            if row.get("published_at") is None
            else datetime.fromisoformat(str(row["published_at"]))
        ),
    }
