"""Schemas for universal prepare/commit (Milestone I)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, Field, model_validator

from semantic_memory.models.enums import (
    AssumptionKind,
    CommitPolicy,
    ExecutionMode,
    ExecutionPlanStatus,
    PlanOpType,
)
from semantic_memory.schemas.common import MutationEnvelope
from semantic_memory.schemas.entities import ExternalReferenceInput


class PlanEntityIntent(BaseModel):
    client_item_id: str = Field(min_length=1)
    canonical_name: str = Field(min_length=1)
    class_key: str = Field(min_length=1)
    namespace_key: str = "core"
    aliases: list[str] = Field(default_factory=list)
    external_reference: ExternalReferenceInput | None = None


class PlanStatementIntent(BaseModel):
    client_item_id: str = Field(min_length=1)
    predicate_key: str = Field(min_length=1)
    namespace_key: str = "core"
    subject_client_item_id: str | None = None
    subject_entity_id: uuid.UUID | None = None
    object_client_item_id: str | None = None
    object_entity_id: uuid.UUID | None = None
    object_string: str | None = None
    object_number: Decimal | None = None
    object_boolean: bool | None = None
    object_datetime: datetime | None = None
    observed_at: datetime | None = None
    valid_from: datetime | None = None
    valid_to: datetime | None = None

    @model_validator(mode="after")
    def _subject_and_object(self) -> PlanStatementIntent:
        if self.subject_client_item_id is None and self.subject_entity_id is None:
            raise ValueError("Statement requires subject_client_item_id or subject_entity_id")
        objects = [
            self.object_client_item_id,
            self.object_entity_id,
            self.object_string,
            self.object_number,
            self.object_boolean,
            self.object_datetime,
        ]
        if sum(1 for value in objects if value is not None) != 1:
            raise ValueError("Exactly one typed object field must be provided")
        return self


class PrepareConstructedRequest(MutationEnvelope):
    """Constructed multi-op intent (assert_batch-shaped) for prepare."""

    entities: list[PlanEntityIntent] = Field(default_factory=list)
    statements: list[PlanStatementIntent] = Field(default_factory=list)
    execution_mode: ExecutionMode = ExecutionMode.SYNC
    commit_policy: CommitPolicy = CommitPolicy.EXPLICIT
    durable: bool = True
    recipient_actor_key: str | None = Field(
        default=None,
        description=(
            "Notification recipient actor key (U4). Defaults to initiator or "
            "MUTATION_DEFAULT_NOTIFICATION_RECIPIENT_KEY."
        ),
    )

    @model_validator(mode="after")
    def _non_empty(self) -> PrepareConstructedRequest:
        if not self.entities and not self.statements:
            raise ValueError("Prepare request must include at least one entity or statement")
        ids = [item.client_item_id for item in self.entities]
        ids += [item.client_item_id for item in self.statements]
        if len(ids) != len(set(ids)):
            raise ValueError("client_item_id values must be unique within a prepare request")
        return self


class PlanAssumption(BaseModel):
    kind: AssumptionKind
    details: dict[str, Any] = Field(default_factory=dict)


class PlanOp(BaseModel):
    op_type: PlanOpType
    client_item_id: str
    payload: dict[str, Any] = Field(default_factory=dict)


class PlanBlocker(BaseModel):
    client_item_id: str | None = None
    error_code: str
    message: str
    details: dict[str, Any] = Field(default_factory=dict)


class ExecutionPlanView(BaseModel):
    plan_id: uuid.UUID
    status: ExecutionPlanStatus
    execution_mode: ExecutionMode
    commit_policy: CommitPolicy
    request_id: uuid.UUID
    idempotency_key: str
    ops: list[PlanOp] = Field(default_factory=list)
    assumptions: list[PlanAssumption] = Field(default_factory=list)
    assumption_hash: str | None = None
    client_id_map: dict[str, uuid.UUID] = Field(default_factory=dict)
    blockers: list[PlanBlocker] = Field(default_factory=list)
    result: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    error_message: str | None = None
    committed_at: datetime | None = None


class CommitPlanRequest(MutationEnvelope):
    """Commit accepts plan id only as semantic input (plus envelope auth)."""

    plan_id: uuid.UUID
