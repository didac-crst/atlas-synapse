"""Learning domain request/response schemas (Milestone L)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class LearningMutationEnvelope(BaseModel):
    """Learning writes AUTO-commit. dry_run and unknown fields are rejected."""

    model_config = ConfigDict(extra="forbid")

    actor_key: str = Field(min_length=1)
    request_id: uuid.UUID
    idempotency_key: str = Field(min_length=1)
    trace_id: uuid.UUID | None = None


class LearningReadRequest(BaseModel):
    """Authorized Learning reads reject unknown fields."""

    model_config = ConfigDict(extra="forbid")

    actor_key: str


class LearningScopeView(BaseModel):
    scope_id: uuid.UUID
    curriculum_entity_id: uuid.UUID
    version: str
    publication_status: str
    readiness_policy_version: str
    curriculum_coverage: Literal["partial", "complete"] = "partial"
    published_at: datetime | None = None


class LearningScopeNodeView(BaseModel):
    node_id: uuid.UUID
    scope_id: uuid.UUID
    parent_node_id: uuid.UUID | None = None
    target_entity_id: uuid.UUID | None = None
    label: str
    node_type: Literal["group", "target"]
    sort_order: int = 0
    weight: Decimal | None = None
    required_mastery: Decimal | None = None
    mandatory: bool = False
    required_assessment_level: str | None = None


class UpsertLearningScopeRequest(LearningMutationEnvelope):
    scope_id: uuid.UUID | None = None
    curriculum_entity_id: uuid.UUID
    version: str = Field(min_length=1)
    readiness_policy_version: str = "v1"
    curriculum_coverage: Literal["partial", "complete"] = Field(
        default="partial",
        description=(
            "partial: enrolled scope is not the complete curriculum or certification. "
            "complete: this scope is the full curriculum boundary."
        ),
    )


class UpsertLearningScopeNodeRequest(LearningMutationEnvelope):
    scope_id: uuid.UUID
    node_id: uuid.UUID | None = None
    parent_node_id: uuid.UUID | None = None
    target_entity_id: uuid.UUID | None = None
    label: str = Field(min_length=1)
    node_type: Literal["group", "target"]
    sort_order: int = 0
    weight: Decimal | None = None
    required_mastery: Decimal | None = None
    mandatory: bool = False
    required_assessment_level: str | None = None


class PublishLearningScopeRequest(LearningMutationEnvelope):
    scope_id: uuid.UUID


class CloneLearningScopeRequest(LearningMutationEnvelope):
    source_scope_id: uuid.UUID
    new_version: str = Field(min_length=1)


class EnrollLearningScopeRequest(LearningMutationEnvelope):
    learner_entity_id: uuid.UUID
    scope_id: uuid.UUID
    priority: int | None = None
    readiness_policy_version: str | None = None


class MigrateLearningEnrollmentRequest(LearningMutationEnvelope):
    enrollment_id: uuid.UUID
    new_scope_id: uuid.UUID
    close_status: Literal["completed", "abandoned"] = "completed"


class CloseLearningEnrollmentRequest(LearningMutationEnvelope):
    enrollment_id: uuid.UUID
    status: Literal["completed", "abandoned", "paused"] = "abandoned"


class UpsertLearningItemRequest(LearningMutationEnvelope):
    learner_entity_id: uuid.UUID
    target_entity_id: uuid.UUID
    priority: int | None = None
    mastery_policy_version: str = "v1_ema_replay"
    next_review_at: datetime | None = None


class AssessmentResultInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target_entity_id: uuid.UUID
    score: Decimal | None = None
    difficulty: str | None = None
    competence_level: str | None = None
    feedback: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)

    @field_validator("score")
    @classmethod
    def _score_bounds(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        if value < 0 or value > 1:
            raise ValueError("score must be in [0, 1]")
        return value


class RecordLearningAssessmentRequest(LearningMutationEnvelope):
    learner_entity_id: uuid.UUID
    evaluator_actor_key: str | None = None
    assessed_at: datetime
    assessment_method: str = Field(min_length=1)
    evaluation_policy_version: str = "v1"
    evidence: dict[str, Any] = Field(default_factory=dict)
    results: list[AssessmentResultInput] = Field(min_length=1)


class CorrectLearningAssessmentResultRequest(LearningMutationEnvelope):
    supersedes_result_id: uuid.UUID
    score: Decimal | None = None
    feedback: str | None = None
    evidence: dict[str, Any] = Field(default_factory=dict)
    assessed_at: datetime | None = None

    @field_validator("score")
    @classmethod
    def _score_bounds(cls, value: Decimal | None) -> Decimal | None:
        if value is None:
            return None
        if value < 0 or value > 1:
            raise ValueError("score must be in [0, 1]")
        return value


class LearningItemView(BaseModel):
    learning_item_id: uuid.UUID
    learner_entity_id: uuid.UUID
    target_entity_id: uuid.UUID
    current_mastery: Decimal | None = None
    mastery_policy_version: str
    last_assessed_at: datetime | None = None
    next_review_at: datetime | None = None
    updated_at: datetime


class LearningEnrollmentView(BaseModel):
    enrollment_id: uuid.UUID
    learner_entity_id: uuid.UUID
    scope_id: uuid.UUID
    status: str
    readiness_policy_version: str


class CurriculumProgressView(BaseModel):
    enrollment_id: uuid.UUID
    scope_id: uuid.UUID
    assessment_coverage_ratio: Decimal = Field(
        description="Assessed target weight / total target weight. Unknown mastery is unassessed."
    )
    average_assessed_mastery: Decimal | None = Field(
        description="Weight-averaged mastery of assessed targets only. Null when none assessed."
    )
    demonstrated_mastery_ratio: Decimal = Field(
        description=(
            "Weight-averaged demonstrated mastery across the enrolled scope. "
            "Unassessed targets contribute 0 demonstrated credit and keep null item mastery."
        )
    )
    scope_ready: bool = Field(
        description="True when every mandatory target in the enrolled scope meets readiness."
    )
    curriculum_ready: bool = Field(
        description=(
            "True only when the enrolled scope is marked curriculum_coverage=complete "
            "and scope_ready is true. Partial scopes cannot imply certification readiness."
        )
    )
    curriculum_coverage: Literal["partial", "complete"]
    completion_ratio: Decimal = Field(
        description=(
            "Compatibility field with legacy threshold-aware completion semantics. "
            "Prefer the split metrics."
        )
    )
    ready: bool = Field(
        description="Compatibility alias of scope_ready. Not certification readiness."
    )


class ListLearningScopesRequest(LearningReadRequest):
    curriculum_entity_id: uuid.UUID | None = None


class GetLearningScopeTreeRequest(LearningReadRequest):
    scope_id: uuid.UUID


class ListLearningEnrollmentsRequest(LearningReadRequest):
    learner_entity_id: uuid.UUID


class ListLearningItemsRequest(LearningReadRequest):
    learner_entity_id: uuid.UUID


class ListLearningAssessmentsRequest(LearningReadRequest):
    learner_entity_id: uuid.UUID
    limit: int = Field(default=100, ge=1, le=500)


class GetLearningAssessmentRequest(LearningReadRequest):
    assessment_id: uuid.UUID


class GetCurriculumProgressRequest(LearningReadRequest):
    enrollment_id: uuid.UUID


class GetLearningMasteryAsOfRequest(LearningReadRequest):
    learning_item_id: uuid.UUID
    as_of_assessed: datetime | None = None
    as_of_recorded: datetime | None = None
    estimation_policy_version: str | None = Field(
        default=None,
        description=(
            "Optional estimator selector. Omit to keep the historical EMA response. "
            "Use v1_ema_replay for the authoritative policy, or a named shadow policy "
            "to include an experimental comparison. Shadow results are not authoritative."
        ),
    )
    compare_shadow: bool = Field(
        default=False,
        description=(
            "When true, include the default shadow-likelihood-v0 comparison beside "
            "the authoritative EMA result. Does not persist mastery or change readiness."
        ),
    )
