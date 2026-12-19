"""Learning MCP agent exposure: authz, prepare/commit, idempotency, history."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.orm import Session
from tests.test_learning import (
    _create_entity,
    _ensure_actor,
    _ensure_learner_actor,
    _publish_simple_scope,
)

from semantic_memory.config import Settings, get_settings
from semantic_memory.exceptions import IdempotencyKeyReusedError, UnauthorizedOperationError
from semantic_memory.mcp.server import build_mcp_tools
from semantic_memory.mcp.surfaces import LEARNING_TOOL_NAMES
from semantic_memory.models.enums import ActorType, CommitPolicy, ExecutionPlanStatus, PlanOpType
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.learning import (
    AssessmentResultInput,
    CorrectLearningAssessmentResultRequest,
    EnrollLearningScopeRequest,
    ListLearningAssessmentsRequest,
    ListLearningItemsRequest,
    RecordLearningAssessmentRequest,
    UpsertLearningScopeRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.learning import LearningService


def _enable_chatgpt_delegate(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LEARNING_DELEGATE_ACTOR_KEYS", '["chatgpt"]')
    get_settings.cache_clear()


def _ensure_chatgpt(session: Session) -> None:
    ActorService(session).ensure(
        ActorEnsureRequest(key="chatgpt", actor_type=ActorType.AGENT)
    )


def test_agent_learning_tools_advertise_typed_schemas() -> None:
    tools = {
        tool.name: tool
        for tool in build_mcp_tools(settings=Settings(mcp_tool_surface="agent"))
    }
    assert LEARNING_TOOL_NAMES <= set(tools)
    for name in LEARNING_TOOL_NAMES:
        payload = tools[name].input_schema["properties"]["payload"]
        assert payload.get("additionalProperties") is False
        assert "actor_key" not in (payload.get("properties") or {})
    assessment = tools["record_learning_assessment"].input_schema["properties"]["payload"]
    assert "learner_entity_id" in assessment["properties"]
    assert "results" in assessment["properties"]
    mutation_tools = {
        "create_learning_scope",
        "upsert_learning_scope_node",
        "publish_learning_scope",
        "clone_learning_scope_version",
        "enroll_learning_scope",
        "migrate_learning_enrollment",
        "upsert_learning_item",
        "record_learning_assessment",
        "correct_learning_assessment_result",
    }
    for name in mutation_tools:
        payload = tools[name].input_schema["properties"]["payload"]
        assert "dry_run" not in (payload.get("properties") or {})
    get_assessment = tools["get_learning_assessment"].input_schema["properties"]["payload"]
    assert "assessment_id" in get_assessment["properties"]


def test_chatgpt_without_delegate_cannot_access_learner(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("LEARNING_DELEGATE_ACTOR_KEYS", raising=False)
    get_settings.cache_clear()
    learner = _create_entity(db_session, class_key="Person")
    _ensure_chatgpt(db_session)
    svc = LearningService(db_session)
    with pytest.raises(UnauthorizedOperationError):
        svc.list_items(
            ListLearningItemsRequest(actor_key="chatgpt", learner_entity_id=learner)
        )


def test_chatgpt_delegate_can_author_enroll_assess_and_read(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_chatgpt_delegate(monkeypatch)
    try:
        _ensure_actor(db_session, "writer")
        _ensure_chatgpt(db_session)
        curriculum = _create_entity(db_session, class_key="Document", name="Curr MCP")
        target = _create_entity(db_session, class_key="Document", name="Skill MCP")
        learner = _create_entity(db_session, class_key="Person", name="Learner MCP")
        scope_id = _publish_simple_scope(
            db_session, curriculum_id=curriculum, target_id=target
        )
        svc = LearningService(db_session)
        enrollment = svc.enroll(
            EnrollLearningScopeRequest(
                actor_key="chatgpt",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                learner_entity_id=learner,
                scope_id=scope_id,
            )
        )
        recorded = svc.record_assessment(
            RecordLearningAssessmentRequest(
                actor_key="chatgpt",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                learner_entity_id=learner,
                assessed_at=datetime.now(UTC),
                assessment_method="quiz",
                results=[
                    AssessmentResultInput(target_entity_id=target, score=Decimal("0.4"))
                ],
            )
        )
        items = svc.list_items(
            ListLearningItemsRequest(actor_key="chatgpt", learner_entity_id=learner)
        )
        history = svc.list_assessments(
            ListLearningAssessmentsRequest(
                actor_key="chatgpt", learner_entity_id=learner
            )
        )
        progress = svc.get_progress(enrollment.enrollment_id, actor_key="chatgpt")
        assert items[0].current_mastery == Decimal("0.4")
        assert history
        assert recorded["assessment_id"]
        assert progress.enrollment_id == enrollment.enrollment_id
        plan = db_session.scalar(
            select(ExecutionPlan).where(
                ExecutionPlan.idempotency_key.is_not(None),
                ExecutionPlan.status == ExecutionPlanStatus.COMMITTED.value,
            )
        )
        assert plan is not None
        learning_plans = [
            row
            for row in db_session.scalars(select(ExecutionPlan)).all()
            if any(
                isinstance(op, dict) and op.get("op_type") == PlanOpType.LEARNING_APPLY.value
                for op in (row.ops_json or [])
            )
        ]
        assert learning_plans
        assert all(row.commit_policy == CommitPolicy.AUTO.value for row in learning_plans)
        assert all(row.status == ExecutionPlanStatus.COMMITTED.value for row in learning_plans)
    finally:
        get_settings.cache_clear()


def test_non_delegate_writer_still_denied_for_learner_resources(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    _enable_chatgpt_delegate(monkeypatch)
    try:
        learner = _create_entity(db_session, class_key="Person")
        _ensure_learner_actor(db_session, learner)
        svc = LearningService(db_session)
        with pytest.raises(UnauthorizedOperationError):
            svc.list_items(
                ListLearningItemsRequest(actor_key="writer", learner_entity_id=learner)
            )
    finally:
        get_settings.cache_clear()


def test_learning_assessment_idempotent_replay_preserves_history(
    db_session: Session,
) -> None:
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    svc = LearningService(db_session)
    key = f"assess-replay-{uuid.uuid4()}"
    assessed_at = datetime(2026, 12, 19, 10, 0, tzinfo=UTC)
    request = RecordLearningAssessmentRequest(
        actor_key=learner_key,
        request_id=uuid.uuid4(),
        idempotency_key=key,
        learner_entity_id=learner,
        assessed_at=assessed_at,
        assessment_method="quiz",
        results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.55"))],
    )
    first = svc.record_assessment(request)
    second = svc.record_assessment(
        request.model_copy(update={"request_id": uuid.uuid4()})
    )
    assert second["assessment_id"] == first["assessment_id"]
    assert second["result_ids"] == first["result_ids"]
    n = db_session.execute(
        text(
            "SELECT count(*) FROM learning_assessment "
            "WHERE learner_entity_id = :learner"
        ),
        {"learner": learner},
    ).scalar_one()
    assert n == 1
    history = svc.list_assessments(
        ListLearningAssessmentsRequest(actor_key=learner_key, learner_entity_id=learner)
    )
    assert len(history) == 1

    with pytest.raises(IdempotencyKeyReusedError):
        svc.record_assessment(
            request.model_copy(
                update={
                    "request_id": uuid.uuid4(),
                    "assessment_method": "oral",
                }
            )
        )


def test_correction_appends_history_and_replays_idempotently(
    db_session: Session,
) -> None:
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    svc = LearningService(db_session)
    first = svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC),
            assessment_method="quiz",
            results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.2"))],
        )
    )
    key = f"correct-replay-{uuid.uuid4()}"
    correction = CorrectLearningAssessmentResultRequest(
        actor_key=learner_key,
        request_id=uuid.uuid4(),
        idempotency_key=key,
        supersedes_result_id=uuid.UUID(first["result_ids"][0]),
        score=Decimal("0.8"),
    )
    first_correction = svc.correct_result(correction)
    second_correction = svc.correct_result(
        correction.model_copy(update={"request_id": uuid.uuid4()})
    )
    assert second_correction == first_correction
    n = db_session.execute(
        text(
            "SELECT count(*) FROM learning_assessment_result r "
            "JOIN learning_assessment a ON a.id = r.assessment_id "
            "WHERE a.learner_entity_id = :learner"
        ),
        {"learner": learner},
    ).scalar_one()
    assert n == 2
    item = svc.list_items(
        ListLearningItemsRequest(actor_key=learner_key, learner_entity_id=learner)
    )[0]
    assert item.current_mastery == Decimal("0.8")


def test_create_scope_idempotent_replay(db_session: Session) -> None:
    curriculum = _create_entity(db_session, class_key="Document")
    svc = LearningService(db_session)
    key = f"scope-replay-{uuid.uuid4()}"
    request = UpsertLearningScopeRequest(
        actor_key="writer",
        request_id=uuid.uuid4(),
        idempotency_key=key,
        curriculum_entity_id=curriculum,
        version="replay-v1",
    )
    first = svc.create_scope(request)
    second = svc.create_scope(request.model_copy(update={"request_id": uuid.uuid4()}))
    assert second.scope_id == first.scope_id
    n = db_session.execute(
        text(
            "SELECT count(*) FROM learning_scope "
            "WHERE curriculum_entity_id = :curriculum"
        ),
        {"curriculum": curriculum},
    ).scalar_one()
    assert n == 1
