"""Learning domain request/response schemas (Milestone L)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from semantic_memory.schemas.common import MutationEnvelope


class LearningScopeView(BaseModel):
    scope_id: uuid.UUID
    curriculum_entity_id: uuid.UUID
    version: str
    publication_status: str
    readiness_policy_version: str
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


class UpsertLearningScopeRequest(MutationEnvelope):
    scope_id: uuid.UUID | None = None
    curriculum_entity_id: uuid.UUID
    version: str = Field(min_length=1)
    readiness_policy_version: str = "v1"


class UpsertLearningScopeNodeRequest(MutationEnvelope):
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


class PublishLearningScopeRequest(MutationEnvelope):
    scope_id: uuid.UUID


class CloneLearningScopeRequest(MutationEnvelope):
    source_scope_id: uuid.UUID
    new_version: str = Field(min_length=1)


class EnrollLearningScopeRequest(MutationEnvelope):
    learner_entity_id: uuid.UUID
    scope_id: uuid.UUID
    priority: int | None = None
    readiness_policy_version: str | None = None


class MigrateLearningEnrollmentRequest(MutationEnvelope):
    enrollment_id: uuid.UUID
    new_scope_id: uuid.UUID
    close_status: Literal["completed", "abandoned"] = "completed"


class CloseLearningEnrollmentRequest(MutationEnvelope):
    enrollment_id: uuid.UUID
    status: Literal["completed", "abandoned", "paused"] = "abandoned"


class UpsertLearningItemRequest(MutationEnvelope):
    learner_entity_id: uuid.UUID
    target_entity_id: uuid.UUID
    priority: int | None = None
    mastery_policy_version: str = "v1_ema_replay"
    next_review_at: datetime | None = None


class AssessmentResultInput(BaseModel):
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


class RecordLearningAssessmentRequest(MutationEnvelope):
    learner_entity_id: uuid.UUID
    evaluator_actor_key: str | None = None
    assessed_at: datetime
    assessment_method: str = Field(min_length=1)
    evaluation_policy_version: str = "v1"
    evidence: dict[str, Any] = Field(default_factory=dict)
    results: list[AssessmentResultInput] = Field(min_length=1)


class CorrectLearningAssessmentResultRequest(MutationEnvelope):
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
    completion_ratio: Decimal
    ready: bool


class ListLearningScopesRequest(BaseModel):
    actor_key: str
    curriculum_entity_id: uuid.UUID | None = None


class GetLearningScopeTreeRequest(BaseModel):
    actor_key: str
    scope_id: uuid.UUID


class ListLearningEnrollmentsRequest(BaseModel):
    actor_key: str
    learner_entity_id: uuid.UUID


class ListLearningItemsRequest(BaseModel):
    actor_key: str
    learner_entity_id: uuid.UUID


class ListLearningAssessmentsRequest(BaseModel):
    actor_key: str
    learner_entity_id: uuid.UUID
    limit: int = Field(default=100, ge=1, le=500)


class GetCurriculumProgressRequest(BaseModel):
    actor_key: str
    enrollment_id: uuid.UUID


class GetLearningMasteryAsOfRequest(BaseModel):
    actor_key: str
    learning_item_id: uuid.UUID
    as_of_assessed: datetime | None = None
    as_of_recorded: datetime | None = None
