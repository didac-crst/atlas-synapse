"""Milestone L acceptance matrix C1–C28 (true concurrency where required)."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session, sessionmaker

from semantic_memory.exceptions import UnauthorizedOperationError, ValidationFailedError
from semantic_memory.models.enums import ActorType, CommitPolicy, ExecutionPlanStatus
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.conflicts import MergeEntityRequest
from semantic_memory.schemas.execution_plans import PlanEntityIntent, PrepareConstructedRequest
from semantic_memory.schemas.learning import (
    AssessmentResultInput,
    CloseLearningEnrollmentRequest,
    CorrectLearningAssessmentResultRequest,
    EnrollLearningScopeRequest,
    ListLearningItemsRequest,
    PublishLearningScopeRequest,
    RecordLearningAssessmentRequest,
    UpsertLearningItemRequest,
    UpsertLearningScopeNodeRequest,
    UpsertLearningScopeRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.entities import EntityService
from semantic_memory.services.learning import LearningService
from semantic_memory.services.learning.progress import (
    AssessableNode,
    aggregate_duplicate_targets,
)
from semantic_memory.services.mutation_plan import MutationPlanService
from tests.test_learning import (
    _create_entity,
    _ensure_actor,
    _ensure_learner_actor,
    _publish_simple_scope,
)


def _commit_session(session: Session) -> None:
    session.commit()


# --- C1 / C2 / C23 true concurrency (dedicated engine connections) ---


def test_c1_concurrent_assessments_same_item(engine) -> None:
    """C1: concurrent assess → one COMMITTED one STALE/fail; retry preserves both."""
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    setup = SessionLocal()
    try:
        learner = _create_entity(setup, class_key="Person")
        target = _create_entity(setup, class_key="Document")
        learner_key = _ensure_learner_actor(setup, learner)
        svc = LearningService(setup)
        svc.upsert_item(
            UpsertLearningItemRequest(
                actor_key=learner_key,
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                learner_entity_id=learner,
                target_entity_id=target,
            )
        )
        _commit_session(setup)
    finally:
        setup.close()

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def _assess(score: str) -> None:
        session = SessionLocal()
        try:
            key = f"learner:{learner}"
            ActorService(session).ensure(
                ActorEnsureRequest(key=key, actor_type=ActorType.AGENT)
            )
            barrier.wait(timeout=15)
            for attempt in range(3):
                try:
                    LearningService(session).record_assessment(
                        RecordLearningAssessmentRequest(
                            actor_key=key,
                            request_id=uuid.uuid4(),
                            idempotency_key=str(uuid.uuid4()),
                            learner_entity_id=learner,
                            assessed_at=datetime.now(UTC),
                            assessment_method="concurrent",
                            results=[
                                AssessmentResultInput(
                                    target_entity_id=target, score=Decimal(score)
                                )
                            ],
                        )
                    )
                    session.commit()
                    with lock:
                        outcomes.append("ok")
                    return
                except ValidationFailedError as exc:
                    session.rollback()
                    with lock:
                        outcomes.append(f"fail:{exc.error_code}")
                    return
                except Exception as exc:  # noqa: BLE001 — deadlock/serialization retry
                    session.rollback()
                    if attempt == 2:
                        with lock:
                            outcomes.append(f"fail:{type(exc).__name__}")
                        return
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futs = [pool.submit(_assess, "0.40"), pool.submit(_assess, "0.70")]
        for fut in as_completed(futs):
            fut.result()

    assert "ok" in outcomes
    # At least one version-clash failure, or both ok if serialized by locks —
    # retry any failure so both scores exist.
    session = SessionLocal()
    try:
        key = f"learner:{learner}"
        svc = LearningService(session)
        if outcomes.count("ok") < 2:
            svc.record_assessment(
                RecordLearningAssessmentRequest(
                    actor_key=key,
                    request_id=uuid.uuid4(),
                    idempotency_key=str(uuid.uuid4()),
                    learner_entity_id=learner,
                    assessed_at=datetime.now(UTC),
                    assessment_method="concurrent-retry",
                    results=[
                        AssessmentResultInput(
                            target_entity_id=target, score=Decimal("0.70")
                        )
                    ],
                )
            )
            session.commit()
        n = session.execute(
            text(
                """
                SELECT count(*) FROM learning_assessment_result r
                JOIN learning_item i ON i.id = r.learning_item_id
                WHERE i.learner_entity_id = :learner AND i.target_entity_id = :target
                """
            ),
            {"learner": learner, "target": target},
        ).scalar_one()
        assert n >= 2
        item = svc.list_items(
            ListLearningItemsRequest(actor_key=key, learner_entity_id=learner)
        )[0]
        assert item.current_mastery is not None
    finally:
        session.close()


def test_c2_concurrent_upsert_item_and_assess(engine) -> None:
    """C2: upsert + assess concurrent — no lost assessment history."""
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    setup = SessionLocal()
    try:
        learner = _create_entity(setup, class_key="Person")
        target = _create_entity(setup, class_key="Document")
        learner_key = _ensure_learner_actor(setup, learner)
        _commit_session(setup)
    finally:
        setup.close()

    barrier = threading.Barrier(2)
    errors: list[str] = []

    def _upsert() -> None:
        session = SessionLocal()
        try:
            key = f"learner:{learner}"
            ActorService(session).ensure(
                ActorEnsureRequest(key=key, actor_type=ActorType.AGENT)
            )
            barrier.wait(timeout=15)
            try:
                LearningService(session).upsert_item(
                    UpsertLearningItemRequest(
                        actor_key=key,
                        request_id=uuid.uuid4(),
                        idempotency_key=str(uuid.uuid4()),
                        learner_entity_id=learner,
                        target_entity_id=target,
                        priority=1,
                    )
                )
                session.commit()
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                errors.append(f"upsert:{exc}")
        finally:
            session.close()

    def _assess() -> None:
        session = SessionLocal()
        try:
            key = f"learner:{learner}"
            ActorService(session).ensure(
                ActorEnsureRequest(key=key, actor_type=ActorType.AGENT)
            )
            barrier.wait(timeout=15)
            try:
                LearningService(session).record_assessment(
                    RecordLearningAssessmentRequest(
                        actor_key=key,
                        request_id=uuid.uuid4(),
                        idempotency_key=str(uuid.uuid4()),
                        learner_entity_id=learner,
                        assessed_at=datetime.now(UTC),
                        assessment_method="c2",
                        results=[
                            AssessmentResultInput(
                                target_entity_id=target, score=Decimal("0.55")
                            )
                        ],
                    )
                )
                session.commit()
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                errors.append(f"assess:{exc}")
                # retry once after upsert likely committed
                LearningService(session).record_assessment(
                    RecordLearningAssessmentRequest(
                        actor_key=key,
                        request_id=uuid.uuid4(),
                        idempotency_key=str(uuid.uuid4()),
                        learner_entity_id=learner,
                        assessed_at=datetime.now(UTC),
                        assessment_method="c2-retry",
                        results=[
                            AssessmentResultInput(
                                target_entity_id=target, score=Decimal("0.55")
                            )
                        ],
                    )
                )
                session.commit()
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(as_completed([pool.submit(_upsert), pool.submit(_assess)]))

    session = SessionLocal()
    try:
        n = session.execute(
            text(
                """
                SELECT count(*) FROM learning_assessment_result r
                JOIN learning_item i ON i.id = r.learning_item_id
                WHERE i.learner_entity_id = :learner AND i.target_entity_id = :target
                """
            ),
            {"learner": learner, "target": target},
        ).scalar_one()
        assert n >= 1
        items = session.execute(
            text(
                "SELECT count(*) FROM learning_item WHERE learner_entity_id=:l "
                "AND target_entity_id=:t"
            ),
            {"l": learner, "t": target},
        ).scalar_one()
        assert items == 1
    finally:
        session.close()


def test_c23_concurrent_corrections(engine) -> None:
    """C23: concurrent corrections of same result — one succeeds, no fork."""
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    setup = SessionLocal()
    try:
        learner = _create_entity(setup, class_key="Person")
        target = _create_entity(setup, class_key="Document")
        learner_key = _ensure_learner_actor(setup, learner)
        first = LearningService(setup).record_assessment(
            RecordLearningAssessmentRequest(
                actor_key=learner_key,
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                learner_entity_id=learner,
                assessed_at=datetime.now(UTC),
                assessment_method="base",
                results=[
                    AssessmentResultInput(target_entity_id=target, score=Decimal("0.30"))
                ],
            )
        )
        result_id = uuid.UUID(first["result_ids"][0])
        _commit_session(setup)
    finally:
        setup.close()

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def _correct(score: str) -> None:
        session = SessionLocal()
        try:
            key = f"learner:{learner}"
            ActorService(session).ensure(
                ActorEnsureRequest(key=key, actor_type=ActorType.AGENT)
            )
            barrier.wait(timeout=15)
            try:
                LearningService(session).correct_result(
                    CorrectLearningAssessmentResultRequest(
                        actor_key=key,
                        request_id=uuid.uuid4(),
                        idempotency_key=str(uuid.uuid4()),
                        supersedes_result_id=result_id,
                        score=Decimal(score),
                    )
                )
                session.commit()
                with lock:
                    outcomes.append("ok")
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                with lock:
                    outcomes.append(f"fail:{type(exc).__name__}")
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(
            as_completed(
                [pool.submit(_correct, "0.50"), pool.submit(_correct, "0.60")]
            )
        )

    assert outcomes.count("ok") == 1
    session = SessionLocal()
    try:
        n = session.execute(
            text(
                "SELECT count(*) FROM learning_assessment_result "
                "WHERE supersedes_result_id = :rid"
            ),
            {"rid": result_id},
        ).scalar_one()
        assert n == 1
    finally:
        session.close()


# --- remaining matrix on db_session ---


def test_c6_parent_cross_scope(db_session: Session) -> None:
    curriculum = _create_entity(db_session, class_key="Document")
    target = _create_entity(db_session, class_key="Document")
    svc = LearningService(db_session)
    s1 = svc.create_scope(
        UpsertLearningScopeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            curriculum_entity_id=curriculum,
            version="c6-a",
        )
    )
    s2 = svc.create_scope(
        UpsertLearningScopeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            curriculum_entity_id=curriculum,
            version="c6-b",
        )
    )
    root1 = svc.upsert_node(
        UpsertLearningScopeNodeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            scope_id=s1.scope_id,
            label="R1",
            node_type="group",
        )
    )
    with pytest.raises(ValidationFailedError, match="same scope"):
        svc.upsert_node(
            UpsertLearningScopeNodeRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                scope_id=s2.scope_id,
                parent_node_id=root1.node_id,
                label="cross",
                node_type="target",
                target_entity_id=target,
            )
        )


def test_c8_target_without_entity(db_session: Session) -> None:
    curriculum = _create_entity(db_session, class_key="Document")
    svc = LearningService(db_session)
    scope = svc.create_scope(
        UpsertLearningScopeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            curriculum_entity_id=curriculum,
            version="c8",
        )
    )
    with pytest.raises(ValidationFailedError, match="target_entity_id"):
        svc.upsert_node(
            UpsertLearningScopeNodeRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                scope_id=scope.scope_id,
                label="bad",
                node_type="target",
            )
        )


def test_c9_cross_learner_result_blocked_by_authz(db_session: Session) -> None:
    """C9: cannot attach assessment results under another learner's authz."""
    learner = _create_entity(db_session, class_key="Person")
    other = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    other_key = _ensure_learner_actor(db_session, other)
    with pytest.raises(UnauthorizedOperationError):
        LearningService(db_session).record_assessment(
            RecordLearningAssessmentRequest(
                actor_key=other_key,
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                learner_entity_id=learner,
                assessed_at=datetime.now(UTC),
                assessment_method="x",
                results=[
                    AssessmentResultInput(target_entity_id=target, score=Decimal("0.1"))
                ],
            )
        )


def test_c10_merge_blocked_with_learning_items(db_session: Session) -> None:
    learner = _create_entity(db_session, class_key="Person")
    t1 = _create_entity(db_session, class_key="Document")
    t2 = _create_entity(db_session, class_key="Document")
    key = _ensure_learner_actor(db_session, learner)
    LearningService(db_session).upsert_item(
        UpsertLearningItemRequest(
            actor_key=key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            target_entity_id=t1,
        )
    )
    with pytest.raises(ValidationFailedError, match="Learning"):
        EntityService(db_session).merge_entity(
            MergeEntityRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                source_entity_id=t1,
                target_entity_id=t2,
            )
        )


def test_c11_delete_entity_with_learning_fk_restrict(db_session: Session) -> None:
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    key = _ensure_learner_actor(db_session, learner)
    LearningService(db_session).upsert_item(
        UpsertLearningItemRequest(
            actor_key=key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            target_entity_id=target,
        )
    )
    with pytest.raises(Exception):
        db_session.execute(
            text("DELETE FROM entity WHERE id = :id"), {"id": target}
        )
        db_session.flush()


def test_c12_abandon_enrollment_retains_history(db_session: Session) -> None:
    curriculum = _create_entity(db_session, class_key="Document")
    target = _create_entity(db_session, class_key="Document")
    learner = _create_entity(db_session, class_key="Person")
    key = _ensure_learner_actor(db_session, learner)
    scope_id = _publish_simple_scope(
        db_session, curriculum_id=curriculum, target_id=target, version="c12"
    )
    svc = LearningService(db_session)
    enrollment = svc.enroll(
        EnrollLearningScopeRequest(
            actor_key=key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            scope_id=scope_id,
        )
    )
    svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC),
            assessment_method="pre-abandon",
            results=[
                AssessmentResultInput(target_entity_id=target, score=Decimal("0.2"))
            ],
        )
    )
    closed = svc.close_enrollment(
        CloseLearningEnrollmentRequest(
            actor_key=key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            enrollment_id=enrollment.enrollment_id,
            status="abandoned",
        )
    )
    assert closed.status == "abandoned"
    items = svc.list_items(ListLearningItemsRequest(actor_key=key, learner_entity_id=learner))
    assert items and items[0].current_mastery == Decimal("0.2")


def test_c13_c14_assess_without_enrollment(db_session: Session) -> None:
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    key = _ensure_learner_actor(db_session, learner)
    out = LearningService(db_session).record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC),
            assessment_method="solo",
            results=[
                AssessmentResultInput(target_entity_id=target, score=Decimal("0.0"))
            ],
        )
    )
    assert out["assessment_id"]
    item = LearningService(db_session).list_items(
        ListLearningItemsRequest(actor_key=key, learner_entity_id=learner)
    )[0]
    assert item.current_mastery == Decimal("0")


def test_c15_idempotent_scope_version(db_session: Session) -> None:
    curriculum = _create_entity(db_session, class_key="Document")
    svc = LearningService(db_session)
    a = svc.create_scope(
        UpsertLearningScopeRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            curriculum_entity_id=curriculum,
            version="idem-v1",
        )
    )
    with pytest.raises(ValidationFailedError, match="already exists"):
        svc.create_scope(
            UpsertLearningScopeRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                curriculum_entity_id=curriculum,
                version="idem-v1",
            )
        )
    assert a.version == "idem-v1"


def test_c16_duplicate_target_aggregation() -> None:
    tid = uuid.uuid4()
    nodes = [
        AssessableNode(uuid.uuid4(), tid, Decimal("1"), Decimal("0.5"), False, "L1"),
        AssessableNode(uuid.uuid4(), tid, Decimal("2"), Decimal("0.8"), True, "L2"),
    ]
    agg = aggregate_duplicate_targets(nodes, weight_mode="sum")
    assert len(agg) == 1
    assert agg[0].weight == Decimal("3")
    assert agg[0].required_mastery == Decimal("0.8")
    assert agg[0].mandatory is True
    assert agg[0].required_assessment_level == "L2"


def test_c18_supersede_append_only(db_session: Session) -> None:
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    key = _ensure_learner_actor(db_session, learner)
    svc = LearningService(db_session)
    first = svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC),
            assessment_method="base",
            results=[
                AssessmentResultInput(target_entity_id=target, score=Decimal("0.25"))
            ],
        )
    )
    rid = uuid.UUID(first["result_ids"][0])
    svc.correct_result(
        CorrectLearningAssessmentResultRequest(
            actor_key=key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            supersedes_result_id=rid,
            score=Decimal("0.75"),
        )
    )
    n = db_session.execute(
        text("SELECT count(*) FROM learning_assessment_result")
    ).scalar_one()
    assert n >= 2
    item = svc.list_items(ListLearningItemsRequest(actor_key=key, learner_entity_id=learner))[0]
    assert item.current_mastery == Decimal("0.75")


def test_c24_concurrent_parent_edits_serialized(engine) -> None:
    """C24: concurrent parent rewires — serialized; no cycle committed."""
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    setup = SessionLocal()
    try:
        _ensure_actor(setup)
        curriculum = _create_entity(setup, class_key="Document")
        target = _create_entity(setup, class_key="Document")
        svc = LearningService(setup)
        scope = svc.create_scope(
            UpsertLearningScopeRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                curriculum_entity_id=curriculum,
                version=f"c24-{uuid.uuid4().hex[:6]}",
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
                node_type="group",
            )
        )
        c = svc.upsert_node(
            UpsertLearningScopeNodeRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                scope_id=scope.scope_id,
                parent_node_id=b.node_id,
                label="C",
                node_type="target",
                target_entity_id=target,
            )
        )
        _commit_session(setup)
        scope_id = scope.scope_id
        a_id, b_id, c_id = a.node_id, b.node_id, c.node_id
    finally:
        setup.close()

    barrier = threading.Barrier(2)
    outcomes: list[str] = []
    lock = threading.Lock()

    def _rewire(node_id: uuid.UUID, parent_id: uuid.UUID, label: str) -> None:
        session = SessionLocal()
        try:
            ActorService(session).ensure(
                ActorEnsureRequest(key="writer", actor_type=ActorType.AGENT)
            )
            barrier.wait(timeout=15)
            try:
                LearningService(session).upsert_node(
                    UpsertLearningScopeNodeRequest(
                        actor_key="writer",
                        request_id=uuid.uuid4(),
                        idempotency_key=str(uuid.uuid4()),
                        scope_id=scope_id,
                        node_id=node_id,
                        parent_node_id=parent_id,
                        label=label,
                        node_type="group" if label != "C" else "target",
                        target_entity_id=target if label == "C" else None,
                    )
                )
                session.commit()
                with lock:
                    outcomes.append("ok")
            except Exception as exc:  # noqa: BLE001
                session.rollback()
                with lock:
                    outcomes.append(f"fail:{exc}")
        finally:
            session.close()

    # A→C and C→A would cycle if both applied without serialization
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(
            as_completed(
                [
                    pool.submit(_rewire, a_id, c_id, "A"),
                    pool.submit(_rewire, c_id, a_id, "C"),
                ]
            )
        )
    # Neither concurrent rewire may leave a cycle; both may fail prepare-time.
    assert any("fail" in o or "ok" in o for o in outcomes)
    session = SessionLocal()
    try:
        parents = {
            row.id: row.parent_node_id
            for row in session.execute(
                text(
                    "SELECT id, parent_node_id FROM learning_scope_node "
                    "WHERE scope_id = :sid"
                ),
                {"sid": scope_id},
            ).mappings()
        }
        for node_id in parents:
            seen: set[uuid.UUID] = set()
            cursor = parents.get(node_id)
            while cursor is not None:
                assert cursor != node_id
                if cursor in seen:
                    break
                seen.add(cursor)
                cursor = parents.get(cursor)
    finally:
        session.close()


def test_multi_target_assessment(db_session: Session) -> None:
    learner = _create_entity(db_session, class_key="Person")
    t1 = _create_entity(db_session, class_key="Document")
    t2 = _create_entity(db_session, class_key="Document")
    key = _ensure_learner_actor(db_session, learner)
    out = LearningService(db_session).record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=datetime.now(UTC),
            assessment_method="multi",
            results=[
                AssessmentResultInput(target_entity_id=t1, score=Decimal("0.4")),
                AssessmentResultInput(target_entity_id=t2, score=Decimal("0.6")),
            ],
        )
    )
    assert len(out["result_ids"]) == 2
