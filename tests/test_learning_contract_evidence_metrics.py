"""Learning mutation contract, evidence retrieval, and split metrics."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.orm import Session
from tests.test_learning import (
    _create_entity,
    _ensure_actor,
    _ensure_learner_actor,
    _publish_simple_scope,
)

from semantic_memory.config import Settings, get_settings
from semantic_memory.exceptions import UnauthorizedOperationError
from semantic_memory.mcp.server import build_mcp_tools
from semantic_memory.mcp.tools import prepare_mcp_mutation_payload
from semantic_memory.schemas.learning import (
    AssessmentResultInput,
    CloneLearningScopeRequest,
    CorrectLearningAssessmentResultRequest,
    EnrollLearningScopeRequest,
    GetLearningAssessmentRequest,
    ListLearningAssessmentsRequest,
    ListLearningItemsRequest,
    MigrateLearningEnrollmentRequest,
    PublishLearningScopeRequest,
    RecordLearningAssessmentRequest,
    UpsertLearningItemRequest,
    UpsertLearningScopeNodeRequest,
    UpsertLearningScopeRequest,
)
from semantic_memory.services.learning import LearningService
from semantic_memory.services.learning.progress import (
    AggregatedTarget,
    assessment_coverage_ratio,
    average_assessed_mastery,
    completion_ratio,
    curriculum_ready,
    demonstrated_mastery_ratio,
    readiness,
)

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

LEARNING_MUTATION_TOOLS = (
    "create_learning_scope",
    "upsert_learning_scope_node",
    "publish_learning_scope",
    "clone_learning_scope_version",
    "enroll_learning_scope",
    "migrate_learning_enrollment",
    "upsert_learning_item",
    "record_learning_assessment",
    "correct_learning_assessment_result",
)


def _envelope(**overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "actor_key": "writer",
        "request_id": str(uuid.uuid4()),
        "idempotency_key": str(uuid.uuid4()),
    }
    payload.update(overrides)
    return payload


def _minimal_mutation_payloads() -> dict[type, dict[str, object]]:
    target = str(uuid.uuid4())
    learner = str(uuid.uuid4())
    scope = str(uuid.uuid4())
    return {
        UpsertLearningScopeRequest: _envelope(
            curriculum_entity_id=str(uuid.uuid4()), version="v1"
        ),
        UpsertLearningScopeNodeRequest: _envelope(
            scope_id=scope, label="Root", node_type="group"
        ),
        PublishLearningScopeRequest: _envelope(scope_id=scope),
        CloneLearningScopeRequest: _envelope(
            source_scope_id=scope, new_version="v2"
        ),
        EnrollLearningScopeRequest: _envelope(
            learner_entity_id=learner, scope_id=scope
        ),
        MigrateLearningEnrollmentRequest: _envelope(
            enrollment_id=str(uuid.uuid4()), new_scope_id=scope
        ),
        UpsertLearningItemRequest: _envelope(
            learner_entity_id=learner, target_entity_id=target
        ),
        RecordLearningAssessmentRequest: _envelope(
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC).isoformat(),
            assessment_method="quiz",
            results=[{"target_entity_id": target, "score": "0.5"}],
        ),
        CorrectLearningAssessmentResultRequest: _envelope(
            supersedes_result_id=str(uuid.uuid4()), score="0.7"
        ),
    }


def _publish_two_target_scope(
    session: Session,
    *,
    curriculum_id: uuid.UUID,
    target_a: uuid.UUID,
    target_b: uuid.UUID,
    curriculum_coverage: str = "partial",
    version: str = "v1",
) -> uuid.UUID:
    svc = LearningService(session)
    scope = svc.create_scope(
        UpsertLearningScopeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            curriculum_entity_id=curriculum_id,
            version=version,
            curriculum_coverage=curriculum_coverage,  # type: ignore[arg-type]
        )
    )
    root = svc.upsert_node(
        UpsertLearningScopeNodeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=scope.scope_id,
            label="Root",
            node_type="group",
        )
    )
    for label, target in (("A", target_a), ("B", target_b)):
        svc.upsert_node(
            UpsertLearningScopeNodeRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                scope_id=scope.scope_id,
                parent_node_id=root.node_id,
                label=label,
                node_type="target",
                target_entity_id=target,
                weight=Decimal("1"),
                required_mastery=Decimal("0.8"),
                mandatory=True,
            )
        )
    published = svc.publish_scope(
        PublishLearningScopeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=scope.scope_id,
        )
    )
    return published.scope_id


def _legacy_fingerprint(request: RecordLearningAssessmentRequest, *, dry_run: bool) -> str:
    payload = request.model_dump(mode="json")
    for key in ("actor_key", "request_id", "trace_id"):
        payload.pop(key, None)
    payload["dry_run"] = dry_run
    raw = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("model", LEARNING_MUTATION_MODELS)
def test_learning_mutation_models_reject_dry_run_and_unknown_fields(model: type) -> None:
    payload = dict(_minimal_mutation_payloads()[model])
    model.model_validate(payload)
    with pytest.raises(ValidationError, match="dry_run"):
        model.model_validate({**payload, "dry_run": True})
    with pytest.raises(ValidationError, match="extra"):
        model.model_validate({**payload, "unexpected_field": "nope"})


def test_agent_learning_mutation_schemas_omit_dry_run() -> None:
    tools = {
        tool.name: tool
        for tool in build_mcp_tools(settings=Settings(mcp_tool_surface="agent"))
    }
    for name in LEARNING_MUTATION_TOOLS:
        payload = tools[name].input_schema["properties"]["payload"]
        assert payload.get("additionalProperties") is False
        assert "dry_run" not in (payload.get("properties") or {})


def test_dry_run_true_cannot_persist_learning_assessment(db_session: Session) -> None:
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    svc = LearningService(db_session)
    recorded = svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC),
            assessment_method="quiz",
            results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.4"))],
        )
    )
    before = db_session.execute(
        text("SELECT count(*) FROM learning_assessment WHERE learner_entity_id = :id"),
        {"id": learner},
    ).scalar_one()
    payload = {
        "request_id": str(uuid.uuid4()),
        "idempotency_key": str(uuid.uuid4()),
        "learner_entity_id": str(learner),
        "assessed_at": datetime.now(UTC).isoformat(),
        "assessment_method": "quiz",
        "results": [{"target_entity_id": str(target), "score": "0.9"}],
        "dry_run": True,
    }
    prepared = prepare_mcp_mutation_payload(db_session, payload)
    with pytest.raises(ValidationError, match="dry_run"):
        RecordLearningAssessmentRequest.model_validate(prepared)
    after = db_session.execute(
        text("SELECT count(*) FROM learning_assessment WHERE learner_entity_id = :id"),
        {"id": learner},
    ).scalar_one()
    assert before == 1
    assert after == before
    detail = svc.get_assessment(
        GetLearningAssessmentRequest(
            actor_key=learner_key,
            assessment_id=uuid.UUID(recorded["assessment_id"]),
        )
    )
    assert detail["assessment_id"] == recorded["assessment_id"]


@pytest.mark.parametrize(
    "path",
    [
        "/v1/learning/scopes",
        "/v1/learning/scopes/nodes",
        "/v1/learning/scopes/publish",
        "/v1/learning/scopes/clone",
        "/v1/learning/enrollments",
        "/v1/learning/enrollments/migrate",
        "/v1/learning/items",
        "/v1/learning/assessments",
        "/v1/learning/assessments/correct",
    ],
)
def test_http_learning_mutations_reject_dry_run(client: TestClient, path: str) -> None:
    dummy = str(uuid.uuid4())
    payloads = {
        "/v1/learning/scopes": {
            "curriculum_entity_id": dummy,
            "version": "v1",
        },
        "/v1/learning/scopes/nodes": {
            "scope_id": dummy,
            "label": "Root",
            "node_type": "group",
        },
        "/v1/learning/scopes/publish": {"scope_id": dummy},
        "/v1/learning/scopes/clone": {"source_scope_id": dummy, "new_version": "v2"},
        "/v1/learning/enrollments": {
            "learner_entity_id": dummy,
            "scope_id": dummy,
        },
        "/v1/learning/enrollments/migrate": {
            "enrollment_id": dummy,
            "new_scope_id": dummy,
        },
        "/v1/learning/items": {
            "learner_entity_id": dummy,
            "target_entity_id": dummy,
        },
        "/v1/learning/assessments": {
            "learner_entity_id": dummy,
            "assessed_at": datetime.now(UTC).isoformat(),
            "assessment_method": "quiz",
            "results": [{"target_entity_id": dummy, "score": "0.5"}],
        },
        "/v1/learning/assessments/correct": {
            "supersedes_result_id": dummy,
            "score": "0.7",
        },
    }
    response = client.post(
        path,
        json={
            "actor_key": "writer",
            "request_id": str(uuid.uuid4()),
            "idempotency_key": str(uuid.uuid4()),
            **payloads[path],
            "dry_run": True,
        },
    )
    assert response.status_code == 422
    body = response.json()
    assert "dry_run" in json.dumps(body)


def test_assessment_evidence_round_trip_and_lightweight_list(db_session: Session) -> None:
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    svc = LearningService(db_session)
    evidence = {
        "scenario": "section-review",
        "question_1": "What is mastery?",
        "actual_answer_1": "demonstrated competence",
    }
    recorded = svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC),
            assessment_method="oral",
            evaluation_policy_version="eval-v3",
            evidence=evidence,
            results=[
                AssessmentResultInput(
                    target_entity_id=target,
                    score=Decimal("0.625"),
                    feedback="partial credit",
                    evidence={"rubric": "5/8"},
                )
            ],
        )
    )
    listed = svc.list_assessments(
        ListLearningAssessmentsRequest(actor_key=learner_key, learner_entity_id=learner)
    )
    assert listed
    assert "evidence" not in listed[0]
    assert "results" not in listed[0]
    detail = svc.get_assessment(
        GetLearningAssessmentRequest(
            actor_key=learner_key, assessment_id=uuid.UUID(recorded["assessment_id"])
        )
    )
    assert detail["evidence"] == evidence
    assert detail["evaluation_policy_version"] == "eval-v3"
    assert detail["results"][0]["evidence"] == {"rubric": "5/8"}
    assert detail["results"][0]["feedback"] == "partial credit"
    assert detail["results"][0]["score"] == "0.6250" or detail["results"][0]["score"] == "0.625"
    assert detail["results"][0]["mastery_policy_version"] == "v1_ema_replay"
    assert detail["results"][0]["mastery_policy_provenance"] == "captured"


def test_historical_mastery_policy_is_not_replaced_by_current_item_policy(
    db_session: Session,
) -> None:
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    svc = LearningService(db_session)
    recorded = svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC),
            assessment_method="quiz",
            evaluation_policy_version="eval-historical",
            results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.4"))],
        )
    )
    svc.upsert_item(
        UpsertLearningItemRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            target_entity_id=target,
            mastery_policy_version="policy-after-change",
        )
    )
    item = svc.list_items(
        ListLearningItemsRequest(actor_key=learner_key, learner_entity_id=learner)
    )[0]
    assert item.mastery_policy_version == "policy-after-change"
    detail = svc.get_assessment(
        GetLearningAssessmentRequest(
            actor_key=learner_key, assessment_id=uuid.UUID(recorded["assessment_id"])
        )
    )
    assert detail["evaluation_policy_version"] == "eval-historical"
    assert detail["results"][0]["mastery_policy_version"] == "v1_ema_replay"
    assert detail["results"][0]["mastery_policy_provenance"] == "captured"
    assert detail["results"][0]["mastery_policy_version"] != item.mastery_policy_version


def test_legacy_dry_run_fingerprint_still_matches_retry_payload(
    db_session: Session,
) -> None:
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    svc = LearningService(db_session)
    request = RecordLearningAssessmentRequest(
        actor_key=learner_key,
        request_id=uuid.uuid4(),
        idempotency_key=f"legacy-fp-{uuid.uuid4()}",
        learner_entity_id=learner,
        assessed_at=datetime(2026, 12, 19, 12, 0, tzinfo=UTC),
        assessment_method="quiz",
        results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.55"))],
    )
    first = svc.record_assessment(request)
    retry = request.model_copy(update={"request_id": uuid.uuid4()})
    assert svc._fingerprint_matches(_legacy_fingerprint(request, dry_run=True), retry)
    assert svc._fingerprint_matches(_legacy_fingerprint(request, dry_run=False), retry)
    replayed = svc.record_assessment(retry)
    assert replayed["assessment_id"] == first["assessment_id"]
    count = db_session.execute(
        text("SELECT count(*) FROM learning_assessment WHERE learner_entity_id = :id"),
        {"id": learner},
    ).scalar_one()
    assert count == 1


def test_cross_actor_cannot_read_assessment_evidence(db_session: Session) -> None:
    get_settings.cache_clear()
    learner = _create_entity(db_session, class_key="Person")
    other = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    other_key = _ensure_learner_actor(db_session, other)
    svc = LearningService(db_session)
    recorded = svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC),
            assessment_method="quiz",
            evidence={"secret": "learner-only"},
            results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.3"))],
        )
    )
    with pytest.raises(UnauthorizedOperationError):
        svc.get_assessment(
            GetLearningAssessmentRequest(
                actor_key=other_key,
                assessment_id=uuid.UUID(recorded["assessment_id"]),
            )
        )
    _ensure_actor(db_session, "writer")
    with pytest.raises(UnauthorizedOperationError):
        svc.get_assessment(
            GetLearningAssessmentRequest(
                actor_key="writer",
                assessment_id=uuid.UUID(recorded["assessment_id"]),
            )
        )


def test_delegate_can_read_assessment_evidence(
    db_session: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LEARNING_DELEGATE_ACTOR_KEYS", '["chatgpt"]')
    get_settings.cache_clear()
    try:
        from semantic_memory.models.enums import ActorType
        from semantic_memory.schemas.actors import ActorEnsureRequest
        from semantic_memory.services.actors import ActorService

        ActorService(db_session).ensure(
            ActorEnsureRequest(key="chatgpt", actor_type=ActorType.AGENT)
        )
        learner = _create_entity(db_session, class_key="Person")
        target = _create_entity(db_session, class_key="Document")
        learner_key = _ensure_learner_actor(db_session, learner)
        svc = LearningService(db_session)
        recorded = svc.record_assessment(
            RecordLearningAssessmentRequest(
                actor_key=learner_key,
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                learner_entity_id=learner,
                assessed_at=datetime.now(UTC),
                assessment_method="quiz",
                evidence={"ok": True},
                results=[
                    AssessmentResultInput(target_entity_id=target, score=Decimal("0.5"))
                ],
            )
        )
        detail = svc.get_assessment(
            GetLearningAssessmentRequest(
                actor_key="chatgpt",
                assessment_id=uuid.UUID(recorded["assessment_id"]),
            )
        )
        assert detail["evidence"] == {"ok": True}
    finally:
        get_settings.cache_clear()


def test_progress_metrics_empty_partial_and_complete_coverage(
    db_session: Session,
) -> None:
    curriculum = _create_entity(db_session, class_key="Document", name="Curr metrics")
    target_a = _create_entity(db_session, class_key="Document", name="Skill A")
    target_b = _create_entity(db_session, class_key="Document", name="Skill B")
    learner = _create_entity(db_session, class_key="Person")
    learner_key = _ensure_learner_actor(db_session, learner)
    scope_id = _publish_two_target_scope(
        db_session,
        curriculum_id=curriculum,
        target_a=target_a,
        target_b=target_b,
        curriculum_coverage="partial",
    )
    svc = LearningService(db_session)
    enrollment = svc.enroll(
        EnrollLearningScopeRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            scope_id=scope_id,
        )
    )
    empty = svc.get_progress(enrollment.enrollment_id, actor_key=learner_key)
    assert empty.assessment_coverage_ratio == Decimal("0")
    assert empty.average_assessed_mastery is None
    assert empty.demonstrated_mastery_ratio == Decimal("0")
    assert empty.scope_ready is False
    assert empty.curriculum_ready is False
    assert empty.ready is False
    assert empty.completion_ratio == Decimal("0")
    assert empty.curriculum_coverage == "partial"

    svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC),
            assessment_method="quiz",
            results=[
                AssessmentResultInput(target_entity_id=target_a, score=Decimal("0.9"))
            ],
        )
    )
    partial = svc.get_progress(enrollment.enrollment_id, actor_key=learner_key)
    assert partial.assessment_coverage_ratio == Decimal("0.5")
    assert partial.average_assessed_mastery == Decimal("0.9")
    assert partial.demonstrated_mastery_ratio == Decimal("0.45")
    assert partial.scope_ready is False
    assert partial.curriculum_ready is False
    items = {
        item.target_entity_id: item.current_mastery
        for item in svc.list_items(
            ListLearningItemsRequest(actor_key=learner_key, learner_entity_id=learner)
        )
    }
    assert items[target_a] == Decimal("0.9")
    assert target_b not in items or items.get(target_b) is None

    svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC),
            assessment_method="quiz",
            results=[
                AssessmentResultInput(target_entity_id=target_b, score=Decimal("0.9"))
            ],
        )
    )
    complete_scope = svc.get_progress(enrollment.enrollment_id, actor_key=learner_key)
    assert complete_scope.assessment_coverage_ratio == Decimal("1")
    assert complete_scope.average_assessed_mastery == Decimal("0.9")
    assert complete_scope.demonstrated_mastery_ratio == Decimal("0.9")
    assert complete_scope.scope_ready is True
    assert complete_scope.ready is True
    assert complete_scope.curriculum_ready is False
    assert complete_scope.curriculum_coverage == "partial"


def test_complete_curriculum_scope_can_be_curriculum_ready(db_session: Session) -> None:
    curriculum = _create_entity(db_session, class_key="Document")
    target = _create_entity(db_session, class_key="Document")
    learner = _create_entity(db_session, class_key="Person")
    learner_key = _ensure_learner_actor(db_session, learner)
    scope_id = _publish_simple_scope(
        db_session, curriculum_id=curriculum, target_id=target, version="complete-v1"
    )
    # _publish_simple_scope defaults to partial coverage.
    svc = LearningService(db_session)
    enrollment = svc.enroll(
        EnrollLearningScopeRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            scope_id=scope_id,
        )
    )
    svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC),
            assessment_method="quiz",
            results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.9"))],
        )
    )
    partial_ready = svc.get_progress(enrollment.enrollment_id, actor_key=learner_key)
    assert partial_ready.scope_ready is True
    assert partial_ready.curriculum_ready is False

    curriculum2 = _create_entity(db_session, class_key="Document", name="Full curr")
    target2 = _create_entity(db_session, class_key="Document", name="Full skill")
    learner2 = _create_entity(db_session, class_key="Person", name="Full learner")
    learner2_key = _ensure_learner_actor(db_session, learner2)
    full_scope = svc.create_scope(
        UpsertLearningScopeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            curriculum_entity_id=curriculum2,
            version="full-v1",
            curriculum_coverage="complete",
        )
    )
    root = svc.upsert_node(
        UpsertLearningScopeNodeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=full_scope.scope_id,
            label="Root",
            node_type="group",
        )
    )
    svc.upsert_node(
        UpsertLearningScopeNodeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=full_scope.scope_id,
            parent_node_id=root.node_id,
            label="Target",
            node_type="target",
            target_entity_id=target2,
            weight=Decimal("1"),
            required_mastery=Decimal("0.8"),
            mandatory=True,
        )
    )
    svc.publish_scope(
        PublishLearningScopeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=full_scope.scope_id,
        )
    )
    enrollment2 = svc.enroll(
        EnrollLearningScopeRequest(
            actor_key=learner2_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner2,
            scope_id=full_scope.scope_id,
        )
    )
    svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner2_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner2,
            assessed_at=datetime.now(UTC),
            assessment_method="quiz",
            results=[
                AssessmentResultInput(target_entity_id=target2, score=Decimal("0.9"))
            ],
        )
    )
    full = svc.get_progress(enrollment2.enrollment_id, actor_key=learner2_key)
    assert full.scope_ready is True
    assert full.curriculum_ready is True
    assert full.curriculum_coverage == "complete"
    assert full.ready is True


def test_progress_unit_null_and_weighting_semantics() -> None:
    t1 = uuid.uuid4()
    t2 = uuid.uuid4()
    targets = [
        AggregatedTarget(t1, Decimal("1"), Decimal("0.8"), True, None),
        AggregatedTarget(t2, Decimal("3"), Decimal("0.8"), True, None),
    ]
    empty = {t1: None, t2: None}
    assert assessment_coverage_ratio(targets, empty) == Decimal("0")
    assert average_assessed_mastery(targets, empty) is None
    assert demonstrated_mastery_ratio(targets, empty) == Decimal("0")
    assert readiness(targets, empty) is False
    partial = {t1: Decimal("0.5"), t2: None}
    assert assessment_coverage_ratio(targets, partial) == Decimal("0.25")
    assert average_assessed_mastery(targets, partial) == Decimal("0.5")
    assert demonstrated_mastery_ratio(targets, partial) == Decimal("0.125")
    assert completion_ratio(targets, partial) == Decimal("0")
    full = {t1: Decimal("0.8"), t2: Decimal("1")}
    assert assessment_coverage_ratio(targets, full) == Decimal("1")
    assert average_assessed_mastery(targets, full) == Decimal("0.95")
    assert demonstrated_mastery_ratio(targets, full) == Decimal("0.95")
    assert readiness(targets, full) is True
    assert curriculum_ready(curriculum_coverage="partial", scope_ready=True) is False
    assert curriculum_ready(curriculum_coverage="complete", scope_ready=True) is True
