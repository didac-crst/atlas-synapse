"""Prepare/commit coverage for merge_entity and add_entity_alias."""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from semantic_memory.models import ActorType, EntityStatus
from semantic_memory.models.enums import CommitPolicy, ExecutionPlanStatus
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.execution_plans import (
    PlanAddEntityAliasIntent,
    PlanEntityIntent,
    PlanMergeEntityIntent,
    PrepareConstructedRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.models import Entity


def _ensure_writer(session: Session) -> None:
    ActorService(session).ensure(
        ActorEnsureRequest(key="writer", actor_type=ActorType.AGENT)
    )


def test_plan_add_entity_alias(db_session: Session) -> None:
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
                    canonical_name=f"Alias Target {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
        )
    )
    assert created.status == ExecutionPlanStatus.COMMITTED, created
    entity_id = created.client_id_map["e"]

    aliased = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            aliases=[
                PlanAddEntityAliasIntent(
                    client_item_id="a1",
                    entity_id=entity_id,
                    alias=f"Also Known {uuid.uuid4().hex[:6]}",
                )
            ],
        )
    )
    assert aliased.status == ExecutionPlanStatus.COMMITTED, aliased
    assert aliased.client_id_map["a1"] == entity_id


def test_plan_merge_entity(db_session: Session) -> None:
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
                    canonical_name=f"Merge Source {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                ),
                PlanEntityIntent(
                    client_item_id="tgt",
                    canonical_name=f"Merge Target {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                ),
            ],
        )
    )
    assert created.status == ExecutionPlanStatus.COMMITTED, created
    source_id = created.client_id_map["src"]
    target_id = created.client_id_map["tgt"]

    merged = svc.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            merges=[
                PlanMergeEntityIntent(
                    client_item_id="m1",
                    source_entity_id=source_id,
                    target_entity_id=target_id,
                )
            ],
        )
    )
    assert merged.status == ExecutionPlanStatus.COMMITTED, merged
    assert merged.client_id_map["m1"] == target_id
    source = db_session.get(Entity, source_id)
    target = db_session.get(Entity, target_id)
    assert source is not None and source.status == EntityStatus.MERGED.value
    assert target is not None and target.status == EntityStatus.ACTIVE.value
