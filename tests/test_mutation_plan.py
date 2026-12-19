"""Milestone I: prepare/commit execution plans and AssumptionSet guarantees."""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from semantic_memory.exceptions import IdempotencyKeyReusedError, ValidationFailedError
from semantic_memory.models import ActorType, Entity, OperationLog, Statement
from semantic_memory.models.enums import (
    CommitPolicy,
    EntityStatus,
    ExecutionMode,
    ExecutionPlanStatus,
    OperationStatus,
)
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.models.ontology import OntologyPredicate, OntologyPredicateRevision
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.execution_plans import (
    CommitPlanRequest,
    PlanEntityIntent,
    PlanStatementIntent,
    PrepareConstructedRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.repositories.entities import EntityRepository
from semantic_memory.repositories.ontology import OntologyRepository


def _ensure_writer(session: Session, key: str = "writer") -> None:
    ActorService(session).ensure(
        ActorEnsureRequest(key=key, actor_type=ActorType.AGENT)
    )


def _prepare_entity(
    service: MutationPlanService,
    *,
    name: str,
    class_key: str = "Document",
    idempotency_key: str | None = None,
    commit_policy: CommitPolicy = CommitPolicy.EXPLICIT,
    statements: list[PlanStatementIntent] | None = None,
    subject_entity_id: uuid.UUID | None = None,
) -> object:
    entities = [
        PlanEntityIntent(
            client_item_id="e1",
            canonical_name=name,
            class_key=class_key,
        )
    ]
    stmt_list = list(statements or [])
    if subject_entity_id is not None:
        entities = []
        stmt_list = [
            PlanStatementIntent(
                client_item_id="s1",
                subject_entity_id=subject_entity_id,
                predicate_key="description",
                object_string="linked",
            )
        ]
    return service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=idempotency_key or str(uuid.uuid4()),
            commit_policy=commit_policy,
            entities=entities,
            statements=stmt_list,
        )
    )


def test_prepare_and_commit_creates_entity_and_statement(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    prepared = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            entities=[
                PlanEntityIntent(
                    client_item_id="doc-1",
                    canonical_name="Plan Engine Doc",
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="stmt-1",
                    subject_client_item_id="doc-1",
                    predicate_key="description",
                    object_string="prepared then committed",
                )
            ],
        )
    )
    assert prepared.status == ExecutionPlanStatus.READY
    assert prepared.assumption_hash
    assert any(op.op_type.value == "create_entity" for op in prepared.ops)
    assert any(op.op_type.value == "assert_statement" for op in prepared.ops)

    committed = service.commit(
        CommitPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=prepared.plan_id,
        )
    )
    assert committed.status == ExecutionPlanStatus.COMMITTED
    assert committed.result.get("created_entity_ids")
    entity_id = uuid.UUID(committed.result["created_entity_ids"][0])
    assert db_session.get(Entity, entity_id) is not None
    count = db_session.scalar(
        select(func.count())
        .select_from(Statement)
        .where(Statement.subject_entity_id == entity_id)
    )
    assert count == 1


def test_prepare_without_commit_creates_no_canonical_knowledge(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    before_entities = db_session.scalar(select(func.count()).select_from(Entity)) or 0
    before_statements = db_session.scalar(select(func.count()).select_from(Statement)) or 0
    prepared = _prepare_entity(service, name=f"Prep Only {uuid.uuid4().hex[:8]}")
    assert prepared.status == ExecutionPlanStatus.READY
    planned_id = uuid.UUID(
        next(op.payload["entity_id"] for op in prepared.ops if op.op_type.value == "create_entity")
    )
    assert db_session.get(Entity, planned_id) is None
    after_entities = db_session.scalar(select(func.count()).select_from(Entity)) or 0
    after_statements = db_session.scalar(select(func.count()).select_from(Statement)) or 0
    assert after_entities == before_entities
    assert after_statements == before_statements


def test_ready_plan_ops_immutable(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    prepared = _prepare_entity(service, name=f"Immutable {uuid.uuid4().hex[:8]}")
    plan = db_session.get(ExecutionPlan, prepared.plan_id)
    assert plan is not None
    plan.ops_json = [{"op_type": "create_entity", "client_item_id": "x", "payload": {}}]
    with pytest.raises(Exception, match="immutable"):
        db_session.flush()
    db_session.rollback()


def test_prepare_idempotent_replay(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    request = PrepareConstructedRequest(
        actor_key="writer",
        request_id=uuid.uuid4(),
        idempotency_key="plan-idem-1",
        entities=[
            PlanEntityIntent(
                client_item_id="e1",
                canonical_name="Idem Plan Entity",
                class_key="Document",
            )
        ],
    )
    first = service.prepare_constructed(request)
    second = service.prepare_constructed(request)
    assert first.plan_id == second.plan_id
    assert first.status == second.status == ExecutionPlanStatus.READY


def test_idempotency_key_different_payload_rejected(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    key = f"idem-conflict-{uuid.uuid4().hex[:8]}"
    service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=key,
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name="First Payload",
                    class_key="Document",
                )
            ],
        )
    )
    with pytest.raises(IdempotencyKeyReusedError):
        service.prepare_constructed(
            PrepareConstructedRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=key,
                entities=[
                    PlanEntityIntent(
                        client_item_id="e1",
                        canonical_name="Different Payload",
                        class_key="Document",
                    )
                ],
            )
        )


def test_commit_idempotent(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    prepared = _prepare_entity(service, name=f"Commit Twice {uuid.uuid4().hex[:8]}")
    req = CommitPlanRequest(
        actor_key="writer",
        request_id=uuid.uuid4(),
        idempotency_key=str(uuid.uuid4()),
        plan_id=prepared.plan_id,
    )
    first = service.commit(req)
    second = service.commit(req)
    assert first.status == second.status == ExecutionPlanStatus.COMMITTED
    assert first.result == second.result


def test_auto_commit_policy(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    result = _prepare_entity(
        service,
        name=f"Auto Commit {uuid.uuid4().hex[:8]}",
        commit_policy=CommitPolicy.AUTO,
    )
    assert result.status == ExecutionPlanStatus.COMMITTED


def test_auto_commit_writes_success_operation_log(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    request_id = uuid.uuid4()
    idem = str(uuid.uuid4())
    result = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=request_id,
            idempotency_key=idem,
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=f"Audit Doc {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
        )
    )
    assert result.status == ExecutionPlanStatus.COMMITTED
    op = db_session.scalar(
        select(OperationLog).where(
            OperationLog.operation_name == "execution_plan_auto_commit",
            OperationLog.request_id == request_id,
        )
    )
    assert op is not None
    assert op.status == OperationStatus.SUCCESS.value
    assert op.idempotency_key == idem


def test_async_execution_mode_rejected_when_worker_disabled(db_session: Session) -> None:
    from semantic_memory.config import Settings

    _ensure_writer(db_session)
    settings = Settings(MUTATION_WORKER_ENABLED=False)
    service = MutationPlanService(db_session, settings=settings)
    with pytest.raises(ValidationFailedError, match="durable worker"):
        service.prepare_constructed(
            PrepareConstructedRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                execution_mode=ExecutionMode.ASYNC,
                entities=[
                    PlanEntityIntent(
                        client_item_id="e1",
                        canonical_name="Async Too Early",
                        class_key="Document",
                    )
                ],
            )
        )


def test_mid_commit_failure_rolls_back_canonical_writes(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    prepared = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            entities=[
                PlanEntityIntent(
                    client_item_id="doc-1",
                    canonical_name=f"Rollback Doc {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="stmt-1",
                    subject_client_item_id="doc-1",
                    predicate_key="description",
                    object_string="should not persist",
                )
            ],
        )
    )
    planned_entity_id = uuid.UUID(
        next(op.payload["entity_id"] for op in prepared.ops if op.op_type.value == "create_entity")
    )
    planned_statement_id = uuid.UUID(
        next(
            op.payload["statement_id"]
            for op in prepared.ops
            if op.op_type.value == "assert_statement"
        )
    )
    service._commit.fail_after_ops = 1
    commit_request_id = uuid.uuid4()
    commit_idem = str(uuid.uuid4())
    failed = service.commit(
        CommitPlanRequest(
            actor_key="writer",
            request_id=commit_request_id,
            idempotency_key=commit_idem,
            plan_id=prepared.plan_id,
        )
    )
    assert failed.status == ExecutionPlanStatus.FAILED
    assert failed.error_code == "COMMIT_FAILED"
    assert db_session.get(Entity, planned_entity_id) is None
    assert db_session.get(Statement, planned_statement_id) is None
    # Failed apply must never leave a SUCCESS audit row for this commit.
    op = db_session.scalar(
        select(OperationLog).where(
            OperationLog.operation_name == "execution_plan_commit",
            OperationLog.request_id == commit_request_id,
        )
    )
    assert op is not None
    assert op.status == OperationStatus.REJECTED.value
    assert op.error_code == "COMMIT_FAILED"
    assert op.idempotency_key == commit_idem


def test_negative_dependency_makes_commit_stale(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    name = f"Nash Equilibrium {uuid.uuid4().hex[:8]}"
    prepared = _prepare_entity(service, name=name, class_key="Thing")
    assert prepared.status == ExecutionPlanStatus.READY
    assert any(a.kind.value == "entity_absent_name_class" for a in prepared.assumptions)

    actor = ActorService(db_session).require_active_actor("writer")
    entities = EntityRepository(db_session)
    ontology_class = OntologyRepository(db_session).get_class_by_key(
        namespace_key="core", class_key="Thing"
    )
    assert ontology_class is not None
    rival = entities.create(
        canonical_name=name, created_by_actor_id=actor.id, entity_id=uuid.uuid4()
    )
    entities.add_type(
        entity_id=rival.id, class_id=ontology_class.id, asserted_by_actor_id=actor.id
    )
    db_session.flush()

    committed = service.commit(
        CommitPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=prepared.plan_id,
        )
    )
    assert committed.status == ExecutionPlanStatus.STALE
    assert committed.error_code == "STALE_ASSUMPTIONS"
    planned_entity_id = next(
        uuid.UUID(op.payload["entity_id"])
        for op in prepared.ops
        if op.op_type.value == "create_entity"
    )
    assert db_session.get(Entity, planned_entity_id) is None


def test_ontology_revision_change_makes_commit_stale(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    prepared = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=f"Ont Rev {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    subject_client_item_id="e1",
                    predicate_key="description",
                    object_string="before revision bump",
                )
            ],
        )
    )
    assert prepared.status == ExecutionPlanStatus.READY
    pred_assumption = next(
        a for a in prepared.assumptions if a.kind.value == "ontology_predicate"
    )
    predicate_id = uuid.UUID(str(pred_assumption.details["predicate_id"]))
    old_revision_id = uuid.UUID(str(pred_assumption.details["revision_id"]))
    predicate = db_session.get(OntologyPredicate, predicate_id)
    assert predicate is not None
    old_revision = db_session.get(OntologyPredicateRevision, old_revision_id)
    assert old_revision is not None
    actor = ActorService(db_session).require_active_actor("writer")
    new_revision = OntologyPredicateRevision(
        id=uuid.uuid4(),
        predicate_id=predicate.id,
        revision_number=old_revision.revision_number + 1000,
        label=old_revision.label + " (bumped)",
        description=old_revision.description,
        value_kind=old_revision.value_kind,
        datatype=old_revision.datatype,
        cardinality=old_revision.cardinality,
        is_symmetric=old_revision.is_symmetric,
        is_transitive=old_revision.is_transitive,
        inverse_predicate_id=old_revision.inverse_predicate_id,
        metadata_json=dict(old_revision.metadata_json or {}),
        created_by_actor_id=actor.id,
    )
    db_session.add(new_revision)
    db_session.flush()
    predicate.current_revision_id = new_revision.id
    db_session.flush()

    committed = service.commit(
        CommitPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=prepared.plan_id,
        )
    )
    assert committed.status == ExecutionPlanStatus.STALE
    assert "ontology_predicate_revision_changed" in (committed.error_message or "")


def test_positive_dependency_change_makes_commit_stale(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    # Create a real entity first, then prepare a statement referencing it.
    first = _prepare_entity(
        service,
        name=f"Subject {uuid.uuid4().hex[:8]}",
        commit_policy=CommitPolicy.AUTO,
    )
    subject_id = uuid.UUID(first.result["created_entity_ids"][0])
    prepared = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    subject_entity_id=subject_id,
                    predicate_key="description",
                    object_string="depends on active subject",
                )
            ],
        )
    )
    assert prepared.status == ExecutionPlanStatus.READY
    assert any(a.kind.value == "entity_active" for a in prepared.assumptions)

    subject = db_session.get(Entity, subject_id)
    assert subject is not None
    subject.status = EntityStatus.DEPRECATED.value
    db_session.flush()

    committed = service.commit(
        CommitPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=prepared.plan_id,
        )
    )
    assert committed.status == ExecutionPlanStatus.STALE
    assert "entity_not_active" in (committed.error_message or "")


def test_permission_revoked_between_prepare_and_commit(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    prepared = _prepare_entity(service, name=f"Authz {uuid.uuid4().hex[:8]}")
    actor = ActorService(db_session).require_active_actor("writer")
    # Revoke write while leaving the actor active.
    actor.capabilities = [
        cap for cap in actor.capabilities if cap != "knowledge.write"
    ]
    db_session.flush()

    result = service.commit(
        CommitPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=prepared.plan_id,
        )
    )
    assert result.status == ExecutionPlanStatus.FAILED
    assert result.error_code == "UNAUTHORIZED_OPERATION"


def test_unknown_predicate_blocks_prepare(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    prepared = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name="Block Doc",
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    subject_client_item_id="e1",
                    predicate_key="notARealPredicate",
                    object_string="x",
                )
            ],
        )
    )
    assert prepared.status == ExecutionPlanStatus.BLOCKED
    assert prepared.blockers
    assert prepared.blockers[0].error_code == "UNKNOWN_PREDICATE"


def test_concurrent_negative_dependency_race(engine) -> None:
    """Two concurrent transactions creating the same identity: one COMMITTED, one STALE."""
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    setup = SessionLocal()
    try:
        _ensure_writer(setup)
        setup.commit()
    finally:
        setup.close()

    name = f"Race Entity {uuid.uuid4().hex[:8]}"

    def _prepare_in_own_txn(idem_suffix: str) -> uuid.UUID:
        session = SessionLocal()
        try:
            service = MutationPlanService(session)
            prepared = service.prepare_constructed(
                PrepareConstructedRequest(
                    actor_key="writer",
                    request_id=uuid.uuid4(),
                    idempotency_key=f"race-prep-{idem_suffix}-{uuid.uuid4().hex[:8]}",
                    entities=[
                        PlanEntityIntent(
                            client_item_id="e1",
                            canonical_name=name,
                            class_key="Thing",
                        )
                    ],
                )
            )
            assert prepared.status == ExecutionPlanStatus.READY
            session.commit()
            return prepared.plan_id
        finally:
            session.close()

    plan_a = _prepare_in_own_txn("a")
    plan_b = _prepare_in_own_txn("b")
    barrier = threading.Barrier(2)
    outcomes: dict[str, str] = {}

    def _commit(label: str, plan_id: uuid.UUID) -> None:
        session = SessionLocal()
        try:
            service = MutationPlanService(session)
            barrier.wait(timeout=10)
            result = service.commit(
                CommitPlanRequest(
                    actor_key="writer",
                    request_id=uuid.uuid4(),
                    idempotency_key=f"race-commit-{label}-{uuid.uuid4().hex[:8]}",
                    plan_id=plan_id,
                )
            )
            session.commit()
            outcomes[label] = result.status.value
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(_commit, "a", plan_a),
            pool.submit(_commit, "b", plan_b),
        ]
        for future in as_completed(futures):
            future.result()

    assert set(outcomes.values()) == {
        ExecutionPlanStatus.COMMITTED.value,
        ExecutionPlanStatus.STALE.value,
    }
    session = SessionLocal()
    try:
        ontology_class = OntologyRepository(session).get_class_by_key(
            namespace_key="core", class_key="Thing"
        )
        assert ontology_class is not None
        rows = session.execute(
            text(
                """
                SELECT e.id
                FROM entity e
                JOIN entity_type et ON et.entity_id = e.id
                WHERE e.canonical_name = :name AND et.class_id = :class_id
                """
            ),
            {"name": name, "class_id": ontology_class.id},
        ).fetchall()
        assert len(rows) == 1
    finally:
        session.close()


def test_concurrent_commits_same_plan_one_mutation(engine) -> None:
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    setup = SessionLocal()
    try:
        _ensure_writer(setup)
        service = MutationPlanService(setup)
        prepared = _prepare_entity(
            service, name=f"Same Plan Race {uuid.uuid4().hex[:8]}"
        )
        plan_id = prepared.plan_id
        planned_entity_id = uuid.UUID(
            next(
                op.payload["entity_id"]
                for op in prepared.ops
                if op.op_type.value == "create_entity"
            )
        )
        setup.commit()
    finally:
        setup.close()

    barrier = threading.Barrier(2)
    statuses: list[str] = []

    def _commit_once() -> None:
        session = SessionLocal()
        try:
            svc = MutationPlanService(session)
            barrier.wait(timeout=10)
            result = svc.commit(
                CommitPlanRequest(
                    actor_key="writer",
                    request_id=uuid.uuid4(),
                    idempotency_key=str(uuid.uuid4()),
                    plan_id=plan_id,
                )
            )
            session.commit()
            statuses.append(result.status.value)
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_commit_once), pool.submit(_commit_once)]
        for future in as_completed(futures):
            future.result()

    assert set(statuses) == {ExecutionPlanStatus.COMMITTED.value}
    assert len(statuses) == 2
    session = SessionLocal()
    try:
        assert session.get(Entity, planned_entity_id) is not None
        count = session.scalar(
            select(func.count()).select_from(Entity).where(Entity.id == planned_entity_id)
        )
        assert count == 1
    finally:
        session.close()


def test_prepare_blocks_domain_violation(db_session: Session) -> None:
    """Option B Phase 1: prepare/commit must enforce domain like MutationRunner."""
    _ensure_writer(db_session)
    person = MutationPlanService(db_session).prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="p",
                    canonical_name=f"Domain Person {uuid.uuid4().hex[:8]}",
                    class_key="Person",
                )
            ],
        )
    )
    assert person.status == ExecutionPlanStatus.COMMITTED
    person_id = person.client_id_map["p"]
    from datetime import UTC, datetime

    blocked = MutationPlanService(db_session).prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            entities=[],
            statements=[
                PlanStatementIntent(
                    client_item_id="bad",
                    subject_entity_id=person_id,
                    predicate_key="occurredAt",
                    object_datetime=datetime.now(UTC),
                )
            ],
        )
    )
    assert blocked.status == ExecutionPlanStatus.BLOCKED
    assert any(b.error_code == "DOMAIN_VIOLATION" for b in blocked.blockers)


def test_concurrent_supersede_same_statement_one_committed_one_stale(engine) -> None:
    """Only one concurrent supersede of the same asserted statement may succeed."""
    SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, future=True)
    setup = SessionLocal()
    try:
        _ensure_writer(setup)
        svc = MutationPlanService(setup)
        first = svc.prepare_constructed(
            PrepareConstructedRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                commit_policy=CommitPolicy.AUTO,
                entities=[
                    PlanEntityIntent(
                        client_item_id="e",
                        canonical_name=f"Race Doc {uuid.uuid4().hex[:8]}",
                        class_key="Document",
                    )
                ],
                statements=[
                    PlanStatementIntent(
                        client_item_id="s1",
                        subject_client_item_id="e",
                        predicate_key="description",
                        object_string="race-original",
                    )
                ],
            )
        )
        setup.commit()
        assert first.status == ExecutionPlanStatus.COMMITTED
        prev_id = first.client_id_map["s1"]
    finally:
        setup.close()

    from semantic_memory.schemas.execution_plans import PlanSupersedeIntent

    statuses: list[str] = []
    lock = threading.Lock()

    def _supersede_once(label: str) -> None:
        session = SessionLocal()
        try:
            result = MutationPlanService(session).prepare_constructed(
                PrepareConstructedRequest(
                    actor_key="writer",
                    request_id=uuid.uuid4(),
                    idempotency_key=str(uuid.uuid4()),
                    commit_policy=CommitPolicy.AUTO,
                    supersedes=[
                        PlanSupersedeIntent(
                            client_item_id=f"corr-{label}",
                            previous_statement_id=prev_id,
                            object_string=f"race-{label}",
                        )
                    ],
                )
            )
            session.commit()
            with lock:
                statuses.append(result.status.value)
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(_supersede_once, "a"), pool.submit(_supersede_once, "b")]
        for future in as_completed(futures):
            future.result()

    assert ExecutionPlanStatus.COMMITTED.value in statuses
    assert statuses.count(ExecutionPlanStatus.COMMITTED.value) == 1
    assert set(statuses) <= {
        ExecutionPlanStatus.COMMITTED.value,
        ExecutionPlanStatus.STALE.value,
        ExecutionPlanStatus.BLOCKED.value,
    }
    # Loser may be STALE (lost lock under commit) or BLOCKED (prepare saw superseded).
    assert len(statuses) == 2


def test_retract_idempotent_preserves_history(db_session: Session) -> None:
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    created = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e",
                    canonical_name=f"Retract Doc {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    subject_client_item_id="e",
                    predicate_key="description",
                    object_string="to-retract",
                )
            ],
        )
    )
    stmt_id = created.client_id_map["s1"]
    from semantic_memory.schemas.execution_plans import PlanRetractIntent

    first = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            retracts=[
                PlanRetractIntent(
                    client_item_id="r1",
                    statement_id=stmt_id,
                    reason="cleanup",
                )
            ],
        )
    )
    assert first.status == ExecutionPlanStatus.COMMITTED
    row = db_session.get(Statement, stmt_id)
    assert row is not None
    assert row.status == "retracted"
    assert (row.metadata_json or {}).get("retract_reason") == "cleanup"

    second = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            retracts=[
                PlanRetractIntent(
                    client_item_id="r2",
                    statement_id=stmt_id,
                    reason="again",
                )
            ],
        )
    )
    assert second.status == ExecutionPlanStatus.COMMITTED
    db_session.refresh(row)
    assert row.status == "retracted"
    # History preserved: first reason kept (idempotent no-op does not rewrite).
    assert (row.metadata_json or {}).get("retract_reason") == "cleanup"


def test_governed_supersede_allows_cardinality_one_replacement(db_session: Session) -> None:
    """Final-state cardinality: supersede+replacement in one plan must succeed."""
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    first = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e",
                    canonical_name=f"Corr Doc {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    subject_client_item_id="e",
                    predicate_key="description",
                    object_string="original",
                )
            ],
        )
    )
    assert first.status == ExecutionPlanStatus.COMMITTED
    prev_id = first.client_id_map["s1"]
    from semantic_memory.schemas.execution_plans import PlanSupersedeIntent

    corrected = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            supersedes=[
                PlanSupersedeIntent(
                    client_item_id="s2",
                    previous_statement_id=prev_id,
                    object_string="corrected",
                )
            ],
        )
    )
    assert corrected.status == ExecutionPlanStatus.COMMITTED
    new_id = corrected.client_id_map["s2"]
    assert new_id != prev_id
    prev = db_session.get(Statement, prev_id)
    assert prev is not None
    assert prev.status == "superseded"
    assert prev.superseded_by_statement_id == new_id
    replacement = db_session.get(Statement, new_id)
    assert replacement is not None
    assert replacement.status == "asserted"
    assert replacement.object_string == "corrected"


def test_prepare_blocks_cardinality_one_conflict(db_session: Session) -> None:
    """Option B: invalid canonical cardinality-ONE assertions block before READY."""
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    first = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e",
                    canonical_name=f"Card Doc {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    subject_client_item_id="e",
                    predicate_key="description",
                    object_string="first value",
                )
            ],
        )
    )
    assert first.status == ExecutionPlanStatus.COMMITTED
    entity_id = first.client_id_map["e"]
    second = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            statements=[
                PlanStatementIntent(
                    client_item_id="s2",
                    subject_entity_id=entity_id,
                    predicate_key="description",
                    object_string="second value",
                )
            ],
        )
    )
    assert second.status == ExecutionPlanStatus.BLOCKED
    assert any(b.error_code == "CARDINALITY_VIOLATION" for b in second.blockers)
    # No silent second assert, no conflict-row dual-write.
    from semantic_memory.models.enums import ConflictStatus
    from semantic_memory.services.conflicts import ConflictService

    conflicts = ConflictService(db_session).find_conflicts(
        entity_id=entity_id, status=ConflictStatus.OPEN
    )
    assert not conflicts.conflicts


def test_governed_ontology_apply_via_prepare_commit(db_session: Session) -> None:
    """Ontology apply uses prepare/commit with ONTOLOGY_APPLY; commit is decision-free."""
    from semantic_memory.models import ActorStatus, ProposalStatus
    from semantic_memory.models.capabilities import Capability
    from semantic_memory.repositories.actors import ActorRepository
    from semantic_memory.schemas.execution_plans import PlanOntologyApplyIntent
    from semantic_memory.schemas.proposals import ProposeClassRequest
    from semantic_memory.services.ontology import OntologyService
    from semantic_memory.services.proposals import ProposalService

    ActorService(db_session).ensure(
        ActorEnsureRequest(key="proposer", actor_type=ActorType.AGENT)
    )
    ActorRepository(db_session).create(
        key="ontology-applier",
        actor_type=ActorType.SERVICE,
        status=ActorStatus.ACTIVE,
        capabilities=[
            Capability.ONTOLOGY_READ.value,
            Capability.ONTOLOGY_PROPOSE.value,
            Capability.ONTOLOGY_APPLY.value,
        ],
    )
    proposals = ProposalService(db_session)
    class_key = f"CanaryLab{uuid.uuid4().hex[:6]}"
    proposed = proposals.propose_class(
        ProposeClassRequest(
            actor_key="proposer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            key=class_key,
            label="Canary Lab",
            parent_keys=["Organization"],
        )
    )
    assert proposed.proposal.status == ProposalStatus.IN_REVIEW

    view = MutationPlanService(db_session).prepare_constructed(
        PrepareConstructedRequest(
            actor_key="ontology-applier",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            ontology_applies=[
                PlanOntologyApplyIntent(
                    client_item_id="oa1",
                    proposal_id=proposed.proposal.id,
                )
            ],
        )
    )
    assert view.status == ExecutionPlanStatus.COMMITTED
    assert any(op.op_type.value == "apply_ontology_proposal" for op in view.ops)
    created = OntologyService(db_session).get_class(class_key=class_key)
    assert created.label == "Canary Lab"

    # Idempotent re-apply via prepare/commit preserves ACCEPTED.
    again = MutationPlanService(db_session).prepare_constructed(
        PrepareConstructedRequest(
            actor_key="ontology-applier",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            ontology_applies=[
                PlanOntologyApplyIntent(
                    client_item_id="oa2",
                    proposal_id=proposed.proposal.id,
                )
            ],
        )
    )
    assert again.status == ExecutionPlanStatus.COMMITTED
    refreshed = proposals._governance.get_proposal(proposed.proposal.id)
    assert refreshed is not None
    assert refreshed.status == ProposalStatus.ACCEPTED.value
