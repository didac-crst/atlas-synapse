"""Engine authorization, preview completeness, and frozen merge rewrite."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from semantic_memory.exceptions import UnauthorizedOperationError, ValidationFailedError
from semantic_memory.models import ActorType, Entity, Statement
from semantic_memory.models.capabilities import Capability, DEFAULT_AGENT_CAPABILITIES
from semantic_memory.models.enums import (
    ActorStatus,
    CommitPolicy,
    ExecutionPlanStatus,
    ProposalStatus,
)
from semantic_memory.repositories.actors import ActorRepository
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.batches import AssertBatchRequest, BatchEntityItem
from semantic_memory.schemas.entities import CreateEntityRequest, EntityInput
from semantic_memory.schemas.execution_plans import (
    CommitPlanRequest,
    PlanEntityIntent,
    PlanMergeEntityIntent,
    PlanOntologyApplyIntent,
    PlanStatementIntent,
    PrepareConstructedRequest,
)
from semantic_memory.schemas.proposals import ProposeClassRequest
from semantic_memory.schemas.provenance import EnsureSourceRequest, IngestSourceContentRequest, SourceInput
from semantic_memory.schemas.statements import AssertStatementRequest
from semantic_memory.services.actors import ActorService
from semantic_memory.services.batches import BatchService
from semantic_memory.services.entities import EntityService
from semantic_memory.services.learning.service import LearningService
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.services.proposals import ProposalService
from semantic_memory.services.provenance import ProvenanceService
from semantic_memory.services.statements import StatementService


def _ensure_writer(session: Session) -> None:
    ActorService(session).ensure(
        ActorEnsureRequest(key="writer", actor_type=ActorType.AGENT)
    )


def _restricted_actor(
    session: Session, *, key: str, capabilities: list[str]
) -> None:
    ActorRepository(session).create(
        key=key,
        actor_type=ActorType.AGENT,
        status=ActorStatus.ACTIVE,
        capabilities=capabilities,
    )


def _create_entity(session: Session, *, name: str, actor_key: str = "writer") -> uuid.UUID:
    result = EntityService(session).create_entity(
        CreateEntityRequest(
            actor_key=actor_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            canonical_name=name,
            class_key="Document",
        )
    )
    assert result.entity is not None
    return result.entity.id


def test_knowledge_write_does_not_grant_ontology_apply(db_session: Session) -> None:
    _restricted_actor(
        db_session,
        key="writer-no-ontology",
        capabilities=[
            Capability.KNOWLEDGE_READ.value,
            Capability.KNOWLEDGE_WRITE.value,
            Capability.ONTOLOGY_READ.value,
            Capability.ONTOLOGY_PROPOSE.value,
        ],
    )
    ActorService(db_session).ensure(
        ActorEnsureRequest(key="proposer", actor_type=ActorType.AGENT)
    )
    proposed = ProposalService(db_session).propose_class(
        ProposeClassRequest(
            actor_key="proposer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            key=f"AuthzLab{uuid.uuid4().hex[:6]}",
            label="Authz Lab",
            parent_keys=["Organization"],
        )
    )
    assert proposed.proposal.status == ProposalStatus.IN_REVIEW
    with pytest.raises(UnauthorizedOperationError):
        MutationPlanService(db_session).prepare_constructed(
            PrepareConstructedRequest(
                actor_key="writer-no-ontology",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                ontology_applies=[
                    PlanOntologyApplyIntent(
                        client_item_id="oa1",
                        proposal_id=proposed.proposal.id,
                    )
                ],
            )
        )


def test_mixed_plan_requires_every_operation_capability(db_session: Session) -> None:
    _restricted_actor(
        db_session,
        key="ontology-only",
        capabilities=[
            Capability.ONTOLOGY_READ.value,
            Capability.ONTOLOGY_PROPOSE.value,
            Capability.ONTOLOGY_APPLY.value,
        ],
    )
    with pytest.raises(UnauthorizedOperationError):
        MutationPlanService(db_session).prepare_constructed(
            PrepareConstructedRequest(
                actor_key="ontology-only",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                entities=[
                    PlanEntityIntent(
                        client_item_id="e1",
                        canonical_name=f"Mixed {uuid.uuid4().hex[:6]}",
                        class_key="Document",
                    )
                ],
                ontology_applies=[
                    PlanOntologyApplyIntent(
                        client_item_id="oa1",
                        proposal_id=uuid.uuid4(),
                    )
                ],
            )
        )


def test_ontology_apply_revoked_between_prepare_and_commit(db_session: Session) -> None:
    ActorService(db_session).ensure(
        ActorEnsureRequest(key="proposer", actor_type=ActorType.AGENT)
    )
    _restricted_actor(
        db_session,
        key="ontology-applier",
        capabilities=[
            Capability.ONTOLOGY_READ.value,
            Capability.ONTOLOGY_PROPOSE.value,
            Capability.ONTOLOGY_APPLY.value,
        ],
    )
    proposed = ProposalService(db_session).propose_class(
        ProposeClassRequest(
            actor_key="proposer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            key=f"RevokeLab{uuid.uuid4().hex[:6]}",
            label="Revoke Lab",
            parent_keys=["Organization"],
        )
    )
    svc = MutationPlanService(db_session)
    prepared = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="ontology-applier",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.EXPLICIT,
            ontology_applies=[
                PlanOntologyApplyIntent(
                    client_item_id="oa1",
                    proposal_id=proposed.proposal.id,
                )
            ],
        )
    )
    assert prepared.status == ExecutionPlanStatus.READY, prepared
    assert "ontology.apply" in prepared.preview["required_capabilities"]
    actor = ActorService(db_session).require_active_actor("ontology-applier")
    actor.capabilities = [
        cap for cap in actor.capabilities if cap != Capability.ONTOLOGY_APPLY.value
    ]
    flag_modified(actor, "capabilities")
    db_session.flush()
    result = svc.commit(
        CommitPlanRequest(
            actor_key="ontology-applier",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=prepared.plan_id,
        )
    )
    assert result.status == ExecutionPlanStatus.FAILED
    assert result.error_code == "UNAUTHORIZED_OPERATION"


def test_commit_actor_cannot_change(db_session: Session) -> None:
    _ensure_writer(db_session)
    ActorService(db_session).ensure(
        ActorEnsureRequest(key="other-writer", actor_type=ActorType.AGENT)
    )
    svc = MutationPlanService(db_session)
    prepared = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.EXPLICIT,
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=f"ActorBind {uuid.uuid4().hex[:6]}",
                    class_key="Document",
                )
            ],
        )
    )
    assert prepared.status == ExecutionPlanStatus.READY
    with pytest.raises(ValidationFailedError, match="actor mismatch"):
        svc.commit(
            CommitPlanRequest(
                actor_key="other-writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                plan_id=prepared.plan_id,
            )
        )


def test_ready_plan_preview_lists_anticipated_changes(db_session: Session) -> None:
    _ensure_writer(db_session)
    view = MutationPlanService(db_session).prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.EXPLICIT,
            statements=[
                PlanStatementIntent(
                    client_item_id="s1",
                    predicate_key="name",
                    subject=EntityInput(
                        canonical_name=f"Preview Person {uuid.uuid4().hex[:6]}",
                        class_key="Person",
                    ),
                    object_string="preview",
                )
            ],
        )
    )
    assert view.status == ExecutionPlanStatus.READY, view
    assert view.preview["initiating_actor_id"]
    assert "knowledge.write" in view.preview["required_capabilities"]
    assert any(
        item["kind"] == "nested_entity_create" for item in view.preview["implicit_writes"]
    )
    assert view.preview["anticipated_changes"]


def test_merge_freezes_statement_rewrite_and_stales_on_new_refs(
    db_session: Session,
) -> None:
    _ensure_writer(db_session)
    source = _create_entity(db_session, name=f"Freeze Src {uuid.uuid4().hex[:6]}")
    target = _create_entity(db_session, name=f"Freeze Tgt {uuid.uuid4().hex[:6]}")
    StatementService(db_session).assert_statement(
        AssertStatementRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            subject_entity_id=source,
            predicate_key="description",
            object_string="frozen-rewrite",
        )
    )
    svc = MutationPlanService(db_session)
    prepared = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.EXPLICIT,
            merges=[
                PlanMergeEntityIntent(
                    client_item_id="m1",
                    source_entity_id=source,
                    target_entity_id=target,
                )
            ],
        )
    )
    assert prepared.status == ExecutionPlanStatus.READY, prepared
    merge_op = next(op for op in prepared.ops if op.op_type.value == "merge_entity")
    assert merge_op.payload["statement_rewrites"]
    StatementService(db_session).assert_statement(
        AssertStatementRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            subject_entity_id=source,
            predicate_key="description",
            object_string="appeared-after-prepare",
        )
    )
    stale = svc.commit(
        CommitPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=prepared.plan_id,
        )
    )
    assert stale.status == ExecutionPlanStatus.STALE
    remaining = db_session.scalars(
        select(Statement).where(Statement.subject_entity_id == source)
    ).all()
    assert remaining


def test_assert_batch_dry_run_uses_prepare_without_persisting(
    db_session: Session,
) -> None:
    _ensure_writer(db_session)
    before = db_session.scalar(select(func.count()).select_from(Entity)) or 0
    result = BatchService(db_session).assert_batch(
        AssertBatchRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            dry_run=True,
            entities=[
                BatchEntityItem(
                    client_item_id="doc-1",
                    canonical_name=f"Dry Prepare {uuid.uuid4().hex[:6]}",
                    class_key="Document",
                )
            ],
        )
    )
    assert result.dry_run is True
    assert result.identifiers_provisional is True
    after = db_session.scalar(select(func.count()).select_from(Entity)) or 0
    assert after == before
    assert result.retrieval.get("engine") == "prepare_commit"


def test_ingest_requires_source_management(db_session: Session) -> None:
    _ensure_writer(db_session)
    _restricted_actor(
        db_session,
        key="other-writer",
        capabilities=[cap.value for cap in DEFAULT_AGENT_CAPABILITIES],
    )
    source = ProvenanceService(db_session).ensure_source(
        EnsureSourceRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            source_system="authz",
            external_id=f"src-{uuid.uuid4().hex[:8]}",
            title="owned source",
        )
    )
    blocked = MutationPlanService(db_session).prepare_constructed(
        PrepareConstructedRequest(
            actor_key="other-writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            source_contents=[
                {
                    "client_item_id": "ing1",
                    "source_id": source.source.id,
                    "content": "should not ingest",
                }
            ],
        )
    )
    assert blocked.status == ExecutionPlanStatus.BLOCKED
    assert any(
        b.error_code in {"SOURCE_PERMISSION_DENIED", "UNAUTHORIZED_OPERATION"}
        for b in blocked.blockers
    )


def test_cross_learner_learning_apply_rejected_at_submit(db_session: Session) -> None:
    from semantic_memory.models.enums import PlanOpType
    from semantic_memory.schemas.execution_plans import PlanOp

    learner_a = _create_entity(db_session, name=f"Learner A {uuid.uuid4().hex[:6]}")
    learner_b = _create_entity(db_session, name=f"Learner B {uuid.uuid4().hex[:6]}")
    ActorRepository(db_session).create(
        key=f"learner:{learner_b}",
        actor_type=ActorType.AGENT,
        status=ActorStatus.ACTIVE,
        capabilities=[cap.value for cap in DEFAULT_AGENT_CAPABILITIES],
    )
    with pytest.raises(UnauthorizedOperationError):
        MutationPlanService(db_session).submit_prepared(
            actor_key=f"learner:{learner_b}",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            ops=[
                PlanOp(
                    op_type=PlanOpType.LEARNING_APPLY,
                    client_item_id="learning-1",
                    payload={
                        "actions": [
                            {
                                "type": "upsert_item",
                                "row": {
                                    "id": str(uuid.uuid4()),
                                    "learner_entity_id": str(learner_a),
                                    "target_entity_id": str(learner_a),
                                    "status": "active",
                                },
                            }
                        ]
                    },
                )
            ],
            assumptions=[],
            client_id_map={},
            intent_json={"op": "cross-learner"},
        )
    _ = LearningService
    _ = IngestSourceContentRequest
    _ = SourceInput
