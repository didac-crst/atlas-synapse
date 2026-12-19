"""Phase 1 remaining gaps: merge safety, conflicts, MQ repair, nested identity."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models import ActorType, Statement
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.models.enums import (
    CommitPolicy,
    ExecutionPlanStatus,
    MemoryQualityIssueStatus,
    StatementStatus,
)
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.conflicts import (
    DismissConflictRequest,
    MergeEntityRequest,
    ResolveConflictRequest,
)
from semantic_memory.schemas.entities import (
    AddEntityAliasRequest,
    CreateEntityRequest,
    EntityInput,
)
from semantic_memory.schemas.execution_plans import (
    CommitPlanRequest,
    PlanAddEntityAliasIntent,
    PlanEntityIntent,
    PlanMergeEntityIntent,
    PlanRepairSupersessionIntent,
    PlanStatementIntent,
    PrepareConstructedRequest,
)
from semantic_memory.schemas.memory_quality import ChangeContext
from semantic_memory.schemas.provenance import EnsureSourceRequest
from semantic_memory.schemas.statements import AssertStatementRequest, SupersedeStatementRequest
from semantic_memory.services.actors import ActorService
from semantic_memory.services.conflicts import ConflictService
from semantic_memory.services.entities import EntityService
from semantic_memory.services.memory_quality import MemoryQualityService
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.services.provenance import ProvenanceService
from semantic_memory.services.statements import StatementService


def _ensure_writer(session: Session) -> None:
    ActorService(session).ensure(
        ActorEnsureRequest(key="writer", actor_type=ActorType.AGENT)
    )


def _create_entity(session: Session, *, name: str, class_key: str = "Document") -> uuid.UUID:
    result = EntityService(session).create_entity(
        CreateEntityRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            canonical_name=name,
            class_key=class_key,
        )
    )
    assert result.entity is not None
    return result.entity.id


def test_merge_rejects_source_entity_link(db_session: Session) -> None:
    _ensure_writer(db_session)
    source_ent = _create_entity(db_session, name=f"SrcDoc {uuid.uuid4().hex[:6]}")
    target = _create_entity(db_session, name=f"TgtDoc {uuid.uuid4().hex[:6]}")
    ProvenanceService(db_session).ensure_source(
        EnsureSourceRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            source_system="phase1",
            external_id=f"src-{uuid.uuid4().hex[:8]}",
            title="linked source",
            entity_id=source_ent,
        )
    )
    with pytest.raises(ValidationFailedError, match="functional references"):
        EntityService(db_session).merge_entity(
            MergeEntityRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                source_entity_id=source_ent,
                target_entity_id=target,
            )
        )


def test_plan_merge_blocked_when_unsafe(db_session: Session) -> None:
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
                    client_item_id="src",
                    canonical_name=f"Unsafe Src {uuid.uuid4().hex[:6]}",
                    class_key="Document",
                    external_reference={
                        "source_system": "phase1",
                        "external_id": f"ext-{uuid.uuid4().hex[:8]}",
                    },
                ),
                PlanEntityIntent(
                    client_item_id="tgt",
                    canonical_name=f"Unsafe Tgt {uuid.uuid4().hex[:6]}",
                    class_key="Document",
                ),
            ],
        )
    )
    assert created.status == ExecutionPlanStatus.COMMITTED, created
    blocked = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            merges=[
                PlanMergeEntityIntent(
                    client_item_id="m1",
                    source_entity_id=created.client_id_map["src"],
                    target_entity_id=created.client_id_map["tgt"],
                )
            ],
        )
    )
    assert blocked.status == ExecutionPlanStatus.BLOCKED
    assert any(b.error_code == "VALIDATION_FAILED" for b in blocked.blockers)


def test_merge_still_rewrites_ulkm_statements(db_session: Session) -> None:
    _ensure_writer(db_session)
    source = _create_entity(db_session, name=f"Stmt Src {uuid.uuid4().hex[:6]}")
    target = _create_entity(db_session, name=f"Stmt Tgt {uuid.uuid4().hex[:6]}")
    StatementService(db_session).assert_statement(
        AssertStatementRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            subject_entity_id=source,
            predicate_key="description",
            object_string="kept-via-rewrite",
        )
    )
    EntityService(db_session).merge_entity(
        MergeEntityRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            source_entity_id=source,
            target_entity_id=target,
        )
    )
    moved = db_session.scalars(
        select(Statement).where(Statement.subject_entity_id == target)
    ).all()
    assert moved
    assert not db_session.scalars(
        select(Statement).where(Statement.subject_entity_id == source)
    ).all()


def test_alias_collision_blocks_plan(db_session: Session) -> None:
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
                    client_item_id="a",
                    canonical_name=f"Alias A {uuid.uuid4().hex[:6]}",
                    class_key="Document",
                ),
                PlanEntityIntent(
                    client_item_id="b",
                    canonical_name=f"Alias B {uuid.uuid4().hex[:6]}",
                    class_key="Document",
                ),
            ],
        )
    )
    assert created.status == ExecutionPlanStatus.COMMITTED, created
    shared = f"Shared Alias {uuid.uuid4().hex[:6]}"
    EntityService(db_session).add_entity_alias(
        AddEntityAliasRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            entity_id=created.client_id_map["a"],
            alias=shared,
        )
    )
    blocked = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            aliases=[
                PlanAddEntityAliasIntent(
                    client_item_id="al",
                    entity_id=created.client_id_map["b"],
                    alias=shared,
                )
            ],
        )
    )
    assert blocked.status == ExecutionPlanStatus.BLOCKED
    assert any(b.error_code == "DUPLICATE_ENTITY" for b in blocked.blockers)


def test_competing_merge_second_is_stale(db_session: Session) -> None:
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
                    client_item_id="s",
                    canonical_name=f"Race Src {uuid.uuid4().hex[:6]}",
                    class_key="Document",
                ),
                PlanEntityIntent(
                    client_item_id="t1",
                    canonical_name=f"Race T1 {uuid.uuid4().hex[:6]}",
                    class_key="Document",
                ),
                PlanEntityIntent(
                    client_item_id="t2",
                    canonical_name=f"Race T2 {uuid.uuid4().hex[:6]}",
                    class_key="Document",
                ),
            ],
        )
    )
    assert created.status == ExecutionPlanStatus.COMMITTED, created
    source_id = created.client_id_map["s"]
    t1 = created.client_id_map["t1"]
    t2 = created.client_id_map["t2"]
    first = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.EXPLICIT,
            merges=[
                PlanMergeEntityIntent(
                    client_item_id="m1",
                    source_entity_id=source_id,
                    target_entity_id=t1,
                )
            ],
        )
    )
    second = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.EXPLICIT,
            merges=[
                PlanMergeEntityIntent(
                    client_item_id="m2",
                    source_entity_id=source_id,
                    target_entity_id=t2,
                )
            ],
        )
    )
    assert first.status == ExecutionPlanStatus.READY
    assert second.status == ExecutionPlanStatus.READY
    committed = svc.commit(
        CommitPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=first.plan_id,
        )
    )
    assert committed.status == ExecutionPlanStatus.COMMITTED, committed
    stale = svc.commit(
        CommitPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=second.plan_id,
        )
    )
    assert stale.status == ExecutionPlanStatus.STALE


def test_conflict_resolve_and_dismiss_do_not_mutate_statements(
    db_session: Session,
) -> None:
    _ensure_writer(db_session)
    doc = _create_entity(db_session, name=f"Conflict {uuid.uuid4().hex[:6]}")
    statements = StatementService(db_session)
    a = statements.assert_statement(
        AssertStatementRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            subject_entity_id=doc,
            predicate_key="name",
            object_string="alpha",
        )
    )
    b = statements.assert_statement(
        AssertStatementRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            subject_entity_id=doc,
            predicate_key="name",
            object_string="beta",
        )
    )
    assert a.statement is not None and b.statement is not None
    conflicts = ConflictService(db_session).find_conflicts(entity_id=doc)
    assert conflicts.conflicts
    conflict_id = conflicts.conflicts[0].id
    ConflictService(db_session).resolve_conflict(
        ResolveConflictRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            conflict_id=conflict_id,
            resolution_note="status only",
        )
    )
    for sid in (a.statement.id, b.statement.id):
        row = db_session.get(Statement, sid)
        assert row is not None
        assert row.status == StatementStatus.ASSERTED.value

    # New conflict pair for dismiss
    doc2 = _create_entity(db_session, name=f"Dismiss {uuid.uuid4().hex[:6]}")
    c = statements.assert_statement(
        AssertStatementRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            subject_entity_id=doc2,
            predicate_key="name",
            object_string="one",
        )
    )
    d = statements.assert_statement(
        AssertStatementRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            subject_entity_id=doc2,
            predicate_key="name",
            object_string="two",
        )
    )
    assert c.statement is not None and d.statement is not None
    open_conflicts = ConflictService(db_session).find_conflicts(entity_id=doc2)
    assert open_conflicts.conflicts
    ConflictService(db_session).dismiss_conflict(
        DismissConflictRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            conflict_id=open_conflicts.conflicts[0].id,
        )
    )
    for sid in (c.statement.id, d.statement.id):
        row = db_session.get(Statement, sid)
        assert row is not None
        assert row.status == StatementStatus.ASSERTED.value


def test_nested_entity_input_creates_before_ready(db_session: Session) -> None:
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    name = f"Nested Person {uuid.uuid4().hex[:6]}"
    view = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    predicate_key="name",
                    subject=EntityInput(canonical_name=name, class_key="Person"),
                    object_string=name,
                )
            ],
        )
    )
    assert view.status == ExecutionPlanStatus.COMMITTED, view
    assert any(op.op_type.value == "create_entity" for op in view.ops)
    assert view.client_id_map["s1"]


def test_nested_ambiguous_blocks_and_resume_creates_new_plan(
    db_session: Session,
) -> None:
    _ensure_writer(db_session)
    actor = ActorService(db_session).require_active_actor("writer")
    from semantic_memory.repositories.entities import EntityRepository
    from semantic_memory.repositories.ontology import OntologyRepository

    person = OntologyRepository(db_session).get_class_by_key(
        namespace_key="core", class_key="Person"
    )
    assert person is not None
    repo = EntityRepository(db_session)
    shared = f"AmbigTwin {uuid.uuid4().hex[:6]}"
    left_row = repo.create(canonical_name=shared, created_by_actor_id=actor.id)
    right_row = repo.create(canonical_name=shared, created_by_actor_id=actor.id)
    repo.add_type(entity_id=left_row.id, class_id=person.id, asserted_by_actor_id=actor.id)
    repo.add_type(entity_id=right_row.id, class_id=person.id, asserted_by_actor_id=actor.id)
    left = left_row.id
    right = right_row.id
    svc = MutationPlanService(db_session)
    blocked = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.EXPLICIT,
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    predicate_key="name",
                    subject=EntityInput(canonical_name=shared, class_key="Person"),
                    object_string="chosen",
                )
            ],
        )
    )
    assert blocked.status == ExecutionPlanStatus.BLOCKED
    assert any(b.error_code == "AMBIGUOUS_ENTITY" for b in blocked.blockers)

    resumed = svc.resume_blocked_clarification(
        actor_key="writer",
        blocked_plan_id=blocked.plan_id,
        request_id=uuid.uuid4(),
        idempotency_key=str(uuid.uuid4()),
        statement_client_item_id="s1",
        subject_entity_id=left,
        commit_policy=CommitPolicy.AUTO,
    )
    assert resumed.status == ExecutionPlanStatus.COMMITTED, resumed
    assert resumed.plan_id != blocked.plan_id
    still_blocked = db_session.get(ExecutionPlan, blocked.plan_id)
    assert still_blocked is not None
    assert still_blocked.status == ExecutionPlanStatus.BLOCKED.value


def test_nested_create_stale_when_peer_creates_same_name(db_session: Session) -> None:
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    name = f"Race Nested {uuid.uuid4().hex[:6]}"
    prepared = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.EXPLICIT,
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    predicate_key="name",
                    subject=EntityInput(canonical_name=name, class_key="Person"),
                    object_string=name,
                )
            ],
        )
    )
    assert prepared.status == ExecutionPlanStatus.READY, prepared
    _create_entity(db_session, name=name, class_key="Person")
    stale = svc.commit(
        CommitPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=prepared.plan_id,
        )
    )
    assert stale.status == ExecutionPlanStatus.STALE


def test_ready_plan_cannot_be_resumed_as_clarification(db_session: Session) -> None:
    _ensure_writer(db_session)
    svc = MutationPlanService(db_session)
    ready = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.EXPLICIT,
            entities=[
                PlanEntityIntent(
                    client_item_id="e",
                    canonical_name=f"Ready {uuid.uuid4().hex[:6]}",
                    class_key="Document",
                )
            ],
        )
    )
    assert ready.status == ExecutionPlanStatus.READY
    with pytest.raises(ValidationFailedError, match="BLOCKED"):
        svc.resume_blocked_clarification(
            actor_key="writer",
            blocked_plan_id=ready.plan_id,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            statement_client_item_id="s1",
            subject_entity_id=uuid.uuid4(),
        )


def test_plan_mq_supersession_repair(db_session: Session) -> None:
    _ensure_writer(db_session)
    person = _create_entity(db_session, name=f"MQ Repair {uuid.uuid4().hex[:6]}", class_key="Person")
    statements = StatementService(db_session)
    first = statements.assert_statement(
        AssertStatementRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            subject_entity_id=person,
            predicate_key="name",
            object_string="Old",
        )
    )
    assert first.statement is not None
    second = statements.supersede_statement(
        SupersedeStatementRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            previous_statement_id=first.statement.id,
            object_string="New",
        )
    )
    old = db_session.get(Statement, first.statement.id)
    assert old is not None
    old.superseded_by_statement_id = None
    db_session.flush()
    warnings = MemoryQualityService(db_session).inspect_after_write(
        ChangeContext(
            touched_entity_ids=[person],
            touched_statement_ids=[old.id],
        )
    )
    assert warnings
    issue_id = warnings[0].issue_id
    svc = MutationPlanService(db_session)
    repaired = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            supersession_repairs=[
                PlanRepairSupersessionIntent(
                    client_item_id="r1",
                    issue_id=issue_id,
                    successor_statement_id=second.statement.id,
                )
            ],
        )
    )
    assert repaired.status == ExecutionPlanStatus.COMMITTED, repaired
    row = db_session.get(Statement, old.id)
    assert row is not None
    assert row.superseded_by_statement_id == second.statement.id
    issue = MemoryQualityService(db_session).get_issue(issue_id)
    assert issue is not None
    assert issue.status == MemoryQualityIssueStatus.RESOLVED
