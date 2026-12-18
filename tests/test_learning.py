"""Milestone L: Learning six-table domain acceptance tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from semantic_memory.exceptions import UnauthorizedOperationError, ValidationFailedError
from semantic_memory.models.enums import ActorType, CommitPolicy, ExecutionPlanStatus
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.execution_plans import PlanEntityIntent, PrepareConstructedRequest
from semantic_memory.schemas.learning import (
    AssessmentResultInput,
    CloneLearningScopeRequest,
    CorrectLearningAssessmentResultRequest,
    EnrollLearningScopeRequest,
    GetLearningMasteryAsOfRequest,
    ListLearningAssessmentsRequest,
    ListLearningItemsRequest,
    MigrateLearningEnrollmentRequest,
    PublishLearningScopeRequest,
    RecordLearningAssessmentRequest,
    UpsertLearningItemRequest,
    UpsertLearningScopeNodeRequest,
    UpsertLearningScopeRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.learning import LearningService
from semantic_memory.services.learning.mastery import EvidencePoint, replay_mastery
from semantic_memory.services.mutation_plan import MutationPlanService


def _ensure_actor(session: Session, key: str = "writer") -> None:
    ActorService(session).ensure(ActorEnsureRequest(key=key, actor_type=ActorType.AGENT))


def _ensure_learner_actor(session: Session, learner_entity_id: uuid.UUID) -> str:
    key = f"learner:{learner_entity_id}"
    ActorService(session).ensure(ActorEnsureRequest(key=key, actor_type=ActorType.AGENT))
    return key


def _create_entity(session: Session, *, class_key: str, name: str | None = None) -> uuid.UUID:
    _ensure_actor(session)
    view = MutationPlanService(session).prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=name or f"{class_key} {uuid.uuid4().hex[:8]}",
                    class_key=class_key,
                )
            ],
        )
    )
    assert view.status == ExecutionPlanStatus.COMMITTED
    return view.client_id_map["e1"]


def _publish_simple_scope(
    session: Session, *, curriculum_id: uuid.UUID, target_id: uuid.UUID, version: str = "v1"
) -> uuid.UUID:
    svc = LearningService(session)
    scope = svc.create_scope(
        UpsertLearningScopeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            curriculum_entity_id=curriculum_id,
            version=version,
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
    svc.upsert_node(
        UpsertLearningScopeNodeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=scope.scope_id,
            parent_node_id=root.node_id,
            label="Target",
            node_type="target",
            target_entity_id=target_id,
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


def test_mastery_replay_order_independent_unit() -> None:
    """C19 core: same evidence → same mastery regardless of arrival order."""
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    t1 = datetime(2026, 1, 2, tzinfo=UTC)
    a60 = uuid.uuid4()
    a90 = uuid.uuid4()
    r60 = uuid.uuid4()
    r90 = uuid.uuid4()
    points_chrono = [
        EvidencePoint(r60, a60, t0, t0, Decimal("0.60")),
        EvidencePoint(r90, a90, t1, t1, Decimal("0.90")),
    ]
    points_reverse = list(reversed(points_chrono))
    assert replay_mastery(points_chrono) == replay_mastery(points_reverse)
    # α=0.5: start 0.6 → then 0.5*0.9 + 0.5*0.6 = 0.75
    assert replay_mastery(points_chrono) == Decimal("0.75")


def test_unknown_vs_zero_mastery_unit() -> None:
    """C27: no scored evidence → None (unknown), not 0."""
    assert replay_mastery([]) is None
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    zero = EvidencePoint(uuid.uuid4(), uuid.uuid4(), t0, t0, Decimal("0"))
    assert replay_mastery([zero]) == Decimal("0")


def test_scope_publish_and_immutability(db_session: Session) -> None:
    """C5/C25: published requirements cannot be edited."""
    curriculum = _create_entity(db_session, class_key="Document", name="Curr L")
    target = _create_entity(db_session, class_key="Document", name="Skill L")
    scope_id = _publish_simple_scope(db_session, curriculum_id=curriculum, target_id=target)
    svc = LearningService(db_session)
    with pytest.raises(ValidationFailedError, match="published"):
        svc.upsert_node(
            UpsertLearningScopeNodeRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                scope_id=scope_id,
                label="Hack",
                node_type="group",
            )
        )


def test_enroll_draft_rejected(db_session: Session) -> None:
    """C4."""
    curriculum = _create_entity(db_session, class_key="Document")
    learner = _create_entity(db_session, class_key="Person")
    learner_key = _ensure_learner_actor(db_session, learner)
    svc = LearningService(db_session)
    scope = svc.create_scope(
        UpsertLearningScopeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            curriculum_entity_id=curriculum,
            version="draft-only",
        )
    )
    with pytest.raises(ValidationFailedError, match="published"):
        svc.enroll(
            EnrollLearningScopeRequest(
                actor_key=learner_key,
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                learner_entity_id=learner,
                scope_id=scope.scope_id,
            )
        )


def test_assessment_order_independence_and_late_arrival(db_session: Session) -> None:
    """C19 + C20: chronological vs reverse arrival converge."""
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    svc = LearningService(db_session)

    yesterday = datetime(2026, 12, 17, 10, 0, tzinfo=UTC)
    today = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)

    # Path A: chronological
    svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=yesterday,
            assessment_method="quiz",
            results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.60"))],
        )
    )
    svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=today,
            assessment_method="quiz",
            results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.90"))],
        )
    )
    item_a = svc.list_items(
        ListLearningItemsRequest(actor_key=learner_key, learner_entity_id=learner)
    )[0]
    mastery_a = item_a.current_mastery

    # Path B: reverse arrival on a second learner/target pair
    learner2 = _create_entity(db_session, class_key="Person")
    target2 = _create_entity(db_session, class_key="Document")
    learner2_key = _ensure_learner_actor(db_session, learner2)
    svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner2_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner2,
            assessed_at=today,
            assessment_method="quiz",
            results=[AssessmentResultInput(target_entity_id=target2, score=Decimal("0.90"))],
        )
    )
    svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner2_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner2,
            assessed_at=yesterday,
            assessment_method="quiz",
            results=[AssessmentResultInput(target_entity_id=target2, score=Decimal("0.60"))],
        )
    )
    item_b = svc.list_items(
        ListLearningItemsRequest(actor_key=learner2_key, learner_entity_id=learner2)
    )[0]
    assert mastery_a == item_b.current_mastery == Decimal("0.75")


def test_correction_as_known_vs_retrospective(db_session: Session) -> None:
    """C21 + C22."""
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    svc = LearningService(db_session)
    t_old = datetime(2026, 12, 15, tzinfo=UTC)
    t_later = datetime(2026, 12, 18, tzinfo=UTC)

    first = svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=t_old,
            assessment_method="quiz",
            results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.40"))],
        )
    )
    after_first = datetime.now(UTC)
    svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=t_later,
            assessment_method="quiz",
            results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.80"))],
        )
    )
    item = svc.list_items(
        ListLearningItemsRequest(actor_key=learner_key, learner_entity_id=learner)
    )[0]
    before_correction = item.current_mastery
    assert before_correction == Decimal("0.60")  # 0.5*0.8 + 0.5*0.4

    result_id = uuid.UUID(first["result_ids"][0])
    as_known_before = svc.get_mastery_as_of(
        GetLearningMasteryAsOfRequest(
            actor_key=learner_key,
            learning_item_id=item.learning_item_id,
            as_of_recorded=after_first,
        )
    )
    assert Decimal(str(as_known_before["mastery"])) == Decimal("0.40")

    before_correction_record = datetime.now(UTC)
    svc.correct_result(
        CorrectLearningAssessmentResultRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            supersedes_result_id=result_id,
            score=Decimal("0.90"),
            assessed_at=t_old,
        )
    )
    item = svc.list_items(
        ListLearningItemsRequest(actor_key=learner_key, learner_entity_id=learner)
    )[0]
    # retrospective: 0.9 then 0.8 → 0.5*0.8 + 0.5*0.9 = 0.85
    assert item.current_mastery == Decimal("0.85")

    as_known_still = svc.get_mastery_as_of(
        GetLearningMasteryAsOfRequest(
            actor_key=learner_key,
            learning_item_id=item.learning_item_id,
            as_of_recorded=before_correction_record,
        )
    )
    # Correction recorded after checkpoint → as-known-at still sees original tip
    assert Decimal(str(as_known_still["mastery"])) == Decimal("0.60")

    retrospective = svc.get_mastery_as_of(
        GetLearningMasteryAsOfRequest(
            actor_key=learner_key,
            learning_item_id=item.learning_item_id,
            as_of_assessed=t_later,
        )
    )
    assert Decimal(str(retrospective["mastery"])) == Decimal("0.85")


def test_enrollment_migration_preserves_prior(db_session: Session) -> None:
    """C26."""
    curriculum = _create_entity(db_session, class_key="Document")
    target = _create_entity(db_session, class_key="Document")
    learner = _create_entity(db_session, class_key="Person")
    learner_key = _ensure_learner_actor(db_session, learner)
    scope_v1 = _publish_simple_scope(
        db_session, curriculum_id=curriculum, target_id=target, version="v1"
    )
    scope_v2 = _publish_simple_scope(
        db_session, curriculum_id=curriculum, target_id=target, version="v2"
    )
    svc = LearningService(db_session)
    enrollment = svc.enroll(
        EnrollLearningScopeRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            scope_id=scope_v1,
        )
    )
    prior_id = enrollment.enrollment_id
    migrated = svc.migrate_enrollment(
        MigrateLearningEnrollmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            enrollment_id=prior_id,
            new_scope_id=scope_v2,
        )
    )
    from semantic_memory.repositories.learning import LearningRepository

    repo = LearningRepository(db_session)
    prior = repo.get_enrollment(prior_id)
    assert prior is not None
    assert prior.status == "completed"
    assert prior.scope_id == scope_v1
    assert migrated.scope_id == scope_v2
    assert migrated.enrollment_id != prior_id


def test_unauthorized_cross_learner(db_session: Session) -> None:
    """C17 + C28."""
    learner = _create_entity(db_session, class_key="Person")
    other = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    other_key = _ensure_learner_actor(db_session, other)
    svc = LearningService(db_session)
    with pytest.raises(UnauthorizedOperationError):
        svc.record_assessment(
            RecordLearningAssessmentRequest(
                actor_key=other_key,
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                learner_entity_id=learner,
                assessed_at=datetime.now(UTC),
                assessment_method="quiz",
                results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.5"))],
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
            results=[AssessmentResultInput(target_entity_id=target, score=Decimal("0.5"))],
        )
    )
    with pytest.raises(UnauthorizedOperationError):
        svc.list_items(
            ListLearningItemsRequest(actor_key=other_key, learner_entity_id=learner)
        )
    with pytest.raises(UnauthorizedOperationError):
        svc.list_assessments(
            ListLearningAssessmentsRequest(actor_key=other_key, learner_entity_id=learner)
        )


def test_cycle_blocked_and_clone(db_session: Session) -> None:
    """C7 + clone."""
    curriculum = _create_entity(db_session, class_key="Document")
    target = _create_entity(db_session, class_key="Document")
    svc = LearningService(db_session)
    scope = svc.create_scope(
        UpsertLearningScopeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            curriculum_entity_id=curriculum,
            version="cycle-test",
        )
    )
    a = svc.upsert_node(
        UpsertLearningScopeNodeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=scope.scope_id,
            label="A",
            node_type="group",
        )
    )
    b = svc.upsert_node(
        UpsertLearningScopeNodeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=scope.scope_id,
            parent_node_id=a.node_id,
            label="B",
            node_type="target",
            target_entity_id=target,
        )
    )
    with pytest.raises(ValidationFailedError, match="cycle"):
        svc.upsert_node(
            UpsertLearningScopeNodeRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                scope_id=scope.scope_id,
                node_id=a.node_id,
                parent_node_id=b.node_id,
                label="A",
                node_type="group",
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
    cloned = svc.clone_scope(
        CloneLearningScopeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            source_scope_id=published.scope_id,
            new_version="cycle-test-2",
        )
    )
    assert cloned.publication_status == "draft"
    assert cloned.version == "cycle-test-2"


def test_learning_tables_exist(db_session: Session) -> None:
    rows = db_session.execute(
        text(
            "SELECT tablename FROM pg_tables WHERE schemaname='public' "
            "AND tablename LIKE 'learning_%'"
        )
    ).scalars().all()
    assert {
        "learning_scope",
        "learning_scope_node",
        "learning_enrollment",
        "learning_item",
        "learning_assessment",
        "learning_assessment_result",
    }.issubset(set(rows))
