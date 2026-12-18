"""Bridge assert_batch-shaped payloads onto prepare/commit (Milestone J)."""

from __future__ import annotations

from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models.enums import CommitPolicy, ExecutionMode
from semantic_memory.schemas.batches import AssertBatchRequest
from semantic_memory.schemas.execution_plans import (
    ExecutionPlanView,
    PlanEntityIntent,
    PlanStatementIntent,
    PrepareConstructedRequest,
)
from semantic_memory.services.mutation_plan.service import MutationPlanService


def assert_batch_via_prepare_commit(
    service: MutationPlanService, request: AssertBatchRequest
) -> ExecutionPlanView:
    """Map a constructable AssertBatchRequest onto prepare + auto commit (sync)."""
    if request.dry_run:
        raise ValidationFailedError(
            "prepare/commit bridge does not support dry_run; use legacy assert_batch",
            details={"dry_run": True},
        )
    entities: list[PlanEntityIntent] = []
    for item in request.entities:
        entities.append(
            PlanEntityIntent(
                client_item_id=item.client_item_id,
                canonical_name=item.canonical_name,
                class_key=item.class_key,
                namespace_key=item.namespace_key,
                aliases=list(item.aliases),
                external_reference=item.external_reference,
            )
        )
    statements: list[PlanStatementIntent] = []
    for item in request.statements:
        if item.subject is not None or item.object is not None or item.object_json is not None:
            raise ValidationFailedError(
                "prepare/commit bridge requires client_item_id / entity_id refs "
                "(no nested EntityInput or object_json)",
                details={"client_item_id": item.client_item_id},
            )
        statements.append(
            PlanStatementIntent(
                client_item_id=item.client_item_id,
                predicate_key=item.predicate_key,
                namespace_key=item.namespace_key,
                subject_client_item_id=item.subject_client_item_id,
                subject_entity_id=item.subject_entity_id,
                object_client_item_id=item.object_client_item_id,
                object_entity_id=item.object_entity_id,
                object_string=item.object_string,
                object_number=item.object_number,
                object_boolean=item.object_boolean,
                object_datetime=item.object_datetime,
                observed_at=item.observed_at,
                valid_from=item.valid_from,
                valid_to=item.valid_to,
            )
        )
    prepare = PrepareConstructedRequest(
        actor_key=request.actor_key,
        request_id=request.request_id,
        idempotency_key=request.idempotency_key,
        entities=entities,
        statements=statements,
        execution_mode=ExecutionMode.SYNC,
        commit_policy=CommitPolicy.AUTO,
        durable=True,
    )
    return service.prepare_constructed(prepare)
