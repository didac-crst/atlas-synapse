"""Persistence-control regression coverage for exposed mutation tools."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from semantic_memory.config import Settings
from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.mcp.server import build_all_mcp_tools, build_mcp_tools
from semantic_memory.mcp.surfaces import AGENT_TOOL_NAMES, LEARNING_TOOL_NAMES
from semantic_memory.models.enums import CommitPolicy, ExecutionPlanStatus, TimeEventPrecision
from semantic_memory.schemas.execution_plans import (
    CommitPlanRequest,
    DiscardPlanRequest,
    PlanEntityIntent,
    PrepareConstructedRequest,
)
from semantic_memory.schemas.learning import (
    CloneLearningScopeRequest,
    CorrectLearningAssessmentResultRequest,
    EnrollLearningScopeRequest,
    MigrateLearningEnrollmentRequest,
    PublishLearningScopeRequest,
    RecordLearningAssessmentRequest,
    UpsertLearningItemRequest,
    UpsertLearningScopeNodeRequest,
    UpsertLearningScopeRequest,
)
from semantic_memory.schemas.notifications import AcknowledgeNotificationsRequest
from semantic_memory.schemas.time_events import UpsertTimeEventRequest
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.services.notifications import NotificationService
from semantic_memory.services.time_events import TimeEventService
from tests.test_time_events import _create_doc, _ensure_actor

LEARNING_MUTATION_MODELS = (
    UpsertLearningScopeRequest,
    UpsertLearningScopeNodeRequest,
    PublishLearningScopeRequest,
    CloneLearningScopeRequest,
    EnrollLearningScopeRequest,
    MigrateLearningEnrollmentRequest,
    UpsertLearningItemRequest,
    RecordLearningAssessmentRequest,
    CorrectLearningAssessmentResultRequest,
)

REJECT_DRY_RUN_TOOLS = frozenset(
    {"commit_changes", "discard_changes", "acknowledge_notifications"}
)
LEARNING_MUTATION_TOOLS = LEARNING_TOOL_NAMES - {
    "list_learning_scopes",
    "get_learning_scope_tree",
    "list_learning_enrollments",
    "list_learning_items",
    "list_learning_assessments",
    "get_learning_assessment",
    "get_curriculum_progress",
    "get_learning_mastery_as_of",
}


def _payload_schema(tool) -> dict:
    return (tool.input_schema.get("properties") or {}).get("payload") or {}


def test_agent_mutation_tools_declare_persistence_control() -> None:
    tools = {
        tool.name: tool
        for tool in build_mcp_tools(settings=Settings(mcp_tool_surface="agent"))
    }
    mutation_names = {
        "assert_statement",
        "assert_batch",
        "stage_changes",
        "commit_changes",
        "acknowledge_notifications",
        "upsert_time_event",
        "delete_time_event",
        "correct_statement",
        "retract_statement",
        "repair_supersession_integrity",
        "ensure_source",
        "ingest_source_content",
        "answer_identity_clarification",
        "propose_class",
        "propose_predicate",
        "apply_ontology_proposal",
        "answer_semantic_clarification",
        "challenge_ontology_review",
    } | LEARNING_MUTATION_TOOLS
    assert mutation_names <= AGENT_TOOL_NAMES
    for name in sorted(mutation_names):
        payload = _payload_schema(tools[name])
        properties = payload.get("properties") or {}
        if name in LEARNING_MUTATION_TOOLS:
            assert "dry_run" not in properties
            assert payload.get("additionalProperties") is False
            continue
        if payload.get("additionalProperties") is False:
            assert "dry_run" in properties, name
        if name == "stage_changes":
            assert "commit_policy" in properties


def test_learning_models_reject_dry_run() -> None:
    for model in LEARNING_MUTATION_MODELS:
        assert "dry_run" not in model.model_fields


def test_commit_and_acknowledge_reject_dry_run(db_session: Session) -> None:
    _ensure_actor(db_session)
    with pytest.raises(ValidationFailedError, match="does not support dry_run"):
        MutationPlanService(db_session).commit(
            CommitPlanRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                dry_run=True,
                plan_id=uuid.uuid4(),
            )
        )
    with pytest.raises(ValidationFailedError, match="does not support dry_run"):
        NotificationService(db_session).acknowledge(
            AcknowledgeNotificationsRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                dry_run=True,
                notification_ids=[uuid.uuid4()],
            )
        )


def test_stage_changes_rejects_conflicting_dry_run_and_auto(db_session: Session) -> None:
    _ensure_actor(db_session)
    with pytest.raises(ValidationFailedError, match="conflicts"):
        MutationPlanService(db_session).prepare_constructed(
            PrepareConstructedRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                dry_run=True,
                commit_policy=CommitPolicy.AUTO,
                entities=[
                    PlanEntityIntent(
                        client_item_id="e1",
                        canonical_name="Conflict Doc",
                        class_key="Document",
                    )
                ],
            )
        )


def test_stage_changes_dry_run_persists_ready_plan_not_knowledge(
    db_session: Session,
) -> None:
    _ensure_actor(db_session)
    before_entities = db_session.execute(text("SELECT count(*) FROM entity")).scalar_one()
    key = str(uuid.uuid4())
    request = PrepareConstructedRequest(
        actor_key="writer",
        request_id=uuid.uuid4(),
        idempotency_key=key,
        dry_run=True,
        entities=[
            PlanEntityIntent(
                client_item_id="e1",
                canonical_name=f"Staged {uuid.uuid4().hex[:8]}",
                class_key="Document",
            )
        ],
    )
    first = MutationPlanService(db_session).prepare_constructed(request)
    retry = MutationPlanService(db_session).prepare_constructed(request)
    after_entities = db_session.execute(text("SELECT count(*) FROM entity")).scalar_one()
    plans = db_session.execute(
        text("SELECT count(*) FROM execution_plan WHERE idempotency_key = :key"),
        {"key": key},
    ).scalar_one()
    assert first.status == ExecutionPlanStatus.READY
    assert retry.plan_id == first.plan_id
    assert after_entities == before_entities
    assert plans == 1
    with pytest.raises(ValidationFailedError, match="cannot be committed"):
        MutationPlanService(db_session).commit(
            CommitPlanRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                plan_id=first.plan_id,
            )
        )
    discarded = MutationPlanService(db_session).discard(
        DiscardPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=first.plan_id,
        )
    )
    assert discarded.status == ExecutionPlanStatus.DISCARDED
    stored = MutationPlanService(db_session).get_plan(first.plan_id)
    assert stored.status == ExecutionPlanStatus.DISCARDED
    assert stored.plan_id == first.plan_id
    with pytest.raises(ValidationFailedError, match="not READY"):
        MutationPlanService(db_session).commit(
            CommitPlanRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                plan_id=first.plan_id,
            )
        )


def test_time_event_dry_run_retry_is_idempotent(db_session: Session) -> None:
    entity = _create_doc(db_session)
    before = db_session.execute(text("SELECT count(*) FROM time_event")).scalar_one()
    request = UpsertTimeEventRequest(
        actor_key="writer",
        request_id=uuid.uuid4(),
        idempotency_key=str(uuid.uuid4()),
        dry_run=True,
        title="Retry preview",
        precision=TimeEventPrecision.DAY,
        year=2026,
        month=8,
        day=1,
        entity_ids=[entity],
    )
    first = TimeEventService(db_session).upsert(request)
    second = TimeEventService(db_session).upsert(request)
    after = db_session.execute(text("SELECT count(*) FROM time_event")).scalar_one()
    assert first.plan_id == second.plan_id
    assert after == before
    assert first.plan_id is not None
    with pytest.raises(ValidationFailedError, match="cannot be committed"):
        MutationPlanService(db_session).commit(
            CommitPlanRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                plan_id=first.plan_id,
            )
        )
    discarded = MutationPlanService(db_session).discard(
        DiscardPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=first.plan_id,
        )
    )
    assert discarded.status == ExecutionPlanStatus.DISCARDED
    still = db_session.execute(text("SELECT count(*) FROM time_event")).scalar_one()
    assert still == before


def test_advanced_create_entity_schema_and_registry() -> None:
    names = {tool.name for tool in build_all_mcp_tools()}
    assert "create_entity" in names
    assert REJECT_DRY_RUN_TOOLS <= names
