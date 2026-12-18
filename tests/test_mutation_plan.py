"""Milestone I: prepare/commit execution plans and AssumptionSet."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from semantic_memory.models import ActorType, Entity, Statement
from semantic_memory.models.enums import CommitPolicy, ExecutionPlanStatus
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


def _ensure_writer(session: Session) -> None:
    ActorService(session).ensure(ActorEnsureRequest(key="writer", actor_type=ActorType.AGENT))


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


def test_commit_idempotent(db_session: Session) -> None:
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
                    canonical_name="Commit Twice Doc",
                    class_key="Document",
                )
            ],
        )
    )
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
    result = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name="Auto Commit Doc",
                    class_key="Document",
                )
            ],
        )
    )
    assert result.status == ExecutionPlanStatus.COMMITTED


def test_negative_dependency_makes_commit_stale(db_session: Session) -> None:
    _ensure_writer(db_session)
    service = MutationPlanService(db_session)
    name = f"Nash Equilibrium {uuid.uuid4().hex[:8]}"
    prepared = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            entities=[
                PlanEntityIntent(
                    client_item_id="concept-1",
                    canonical_name=name,
                    class_key="Thing",
                )
            ],
        )
    )
    assert prepared.status == ExecutionPlanStatus.READY
    assert any(
        a.kind.value == "entity_absent_name_class" for a in prepared.assumptions
    )

    # Concurrent create under the negative assumption (same name+class).
    actor = ActorService(db_session).require_active_actor("writer")
    entities = EntityRepository(db_session)
    from semantic_memory.repositories.ontology import OntologyRepository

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
    # Pre-allocated id from the stale plan must not exist as a committed entity.
    planned_entity_id = next(
        uuid.UUID(op.payload["entity_id"])
        for op in prepared.ops
        if op.op_type.value == "create_entity"
    )
    assert db_session.get(Entity, planned_entity_id) is None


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
