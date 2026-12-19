"""Per-operation authorization for prepare/commit (capability + resource)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from semantic_memory.exceptions import UnauthorizedOperationError
from semantic_memory.models.capabilities import Capability
from semantic_memory.models.enums import PlanOpType
from semantic_memory.models.operations import Actor
from semantic_memory.repositories.actors import ActorRepository
from semantic_memory.schemas.execution_plans import PlanAssumption, PlanOp
from semantic_memory.services.actors import ActorService
from semantic_memory.services.mutation_plan.source_authority import actor_may_manage_source

# knowledge.write never implies these specialized capabilities.
OP_REQUIRED_CAPABILITY: dict[str, Capability] = {
    PlanOpType.CREATE_ENTITY.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.ASSERT_STATEMENT.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.SUPERSEDE_STATEMENT.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.RETRACT_STATEMENT.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.UPSERT_TIME_EVENT.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.DELETE_TIME_EVENT.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.LEARNING_APPLY.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.ENSURE_SOURCE.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.INGEST_SOURCE_CONTENT.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.ADD_EVIDENCE.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.MERGE_ENTITY.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.ADD_ENTITY_ALIAS.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.REPAIR_SUPERSESSION_INTEGRITY.value: Capability.KNOWLEDGE_WRITE,
    PlanOpType.APPLY_ONTOLOGY_PROPOSAL.value: Capability.ONTOLOGY_APPLY,
}


def required_capability_for_op(op_type: str) -> Capability:
    try:
        return OP_REQUIRED_CAPABILITY[op_type]
    except KeyError as exc:
        raise UnauthorizedOperationError(
            f"Unknown plan operation '{op_type}' has no authorization mapping",
            details={"op_type": op_type},
        ) from exc


def actor_capability_assumption(*, actor_id: uuid.UUID, capability: Capability | str) -> PlanAssumption:
    from semantic_memory.models.enums import AssumptionKind

    return PlanAssumption(
        kind=AssumptionKind.ACTOR_CAPABILITY,
        details={"actor_id": str(actor_id), "capability": str(capability)},
    )


def learner_access_assumption(*, actor_id: uuid.UUID, learner_entity_id: uuid.UUID) -> PlanAssumption:
    from semantic_memory.models.enums import AssumptionKind

    return PlanAssumption(
        kind=AssumptionKind.LEARNER_ACCESS,
        details={
            "actor_id": str(actor_id),
            "learner_entity_id": str(learner_entity_id),
        },
    )


def merge_statement_set_assumption(
    *, source_entity_id: uuid.UUID, statement_ids: list[str]
) -> PlanAssumption:
    from semantic_memory.models.enums import AssumptionKind

    return PlanAssumption(
        kind=AssumptionKind.MERGE_STATEMENT_SET,
        details={
            "source_entity_id": str(source_entity_id),
            "statement_ids": sorted(statement_ids),
        },
    )


def learner_ids_from_learning_payload(payload: dict[str, Any]) -> set[uuid.UUID]:
    found: set[uuid.UUID] = set()
    for action in payload.get("actions") or []:
        if not isinstance(action, dict):
            continue
        row = action.get("row") if isinstance(action.get("row"), dict) else {}
        for raw in (
            action.get("learner_entity_id"),
            row.get("learner_entity_id") if isinstance(row, dict) else None,
        ):
            if raw:
                found.add(uuid.UUID(str(raw)))
    return found


def freeze_authorization_assumptions(
    session: Session,
    *,
    actor_id: uuid.UUID,
    ops: list[PlanOp],
) -> list[PlanAssumption]:
    """Bind a READY plan to the initiating actor's current grants."""
    assumptions: list[PlanAssumption] = []
    seen_caps: set[str] = set()
    seen_learners: set[uuid.UUID] = set()
    for op in ops:
        cap = required_capability_for_op(op.op_type.value)
        if cap.value not in seen_caps:
            assumptions.append(actor_capability_assumption(actor_id=actor_id, capability=cap))
            seen_caps.add(cap.value)
        if op.op_type == PlanOpType.LEARNING_APPLY:
            for learner_id in learner_ids_from_learning_payload(op.payload):
                if learner_id not in seen_learners:
                    assumptions.append(
                        learner_access_assumption(
                            actor_id=actor_id, learner_entity_id=learner_id
                        )
                    )
                    seen_learners.add(learner_id)
        if op.op_type == PlanOpType.MERGE_ENTITY:
            source_id = uuid.UUID(str(op.payload["source_entity_id"]))
            statement_ids = [
                str(item["statement_id"])
                for item in (op.payload.get("statement_rewrites") or [])
            ]
            assumptions.append(
                merge_statement_set_assumption(
                    source_entity_id=source_id, statement_ids=statement_ids
                )
            )
    _ = session
    return assumptions


def require_plan_authorization(
    session: Session,
    *,
    actor: Actor,
    ops: list[PlanOp] | list[dict[str, Any]],
) -> None:
    """Fail closed if the actor cannot perform every operation on these resources."""
    actors = ActorService(session)
    parsed: list[PlanOp] = [
        item if isinstance(item, PlanOp) else PlanOp.model_validate(item) for item in ops
    ]
    if not parsed:
        actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        return
    for op in parsed:
        actors.require_capability(actor, required_capability_for_op(op.op_type.value))
        _require_resource_permission(session, actor=actor, op=op)


def recheck_plan_authorization(
    session: Session,
    *,
    actor_id: uuid.UUID,
    ops: list[dict[str, Any]] | list[PlanOp],
) -> str | None:
    """Return an authorization failure reason, or None if grants still hold."""
    actor = ActorRepository(session).get(actor_id)
    if actor is None:
        return "authorization_revoked:actor_missing"
    try:
        ActorService(session).require_active_actor(actor.name)
        require_plan_authorization(session, actor=actor, ops=ops)
    except Exception as exc:  # noqa: BLE001 — map domain authz to a commit reason
        code = getattr(exc, "error_code", None)
        if code in {"UNAUTHORIZED_OPERATION", "ACTOR_DISABLED"}:
            return f"authorization_revoked:{code}"
        raise
    return None


def _require_resource_permission(session: Session, *, actor: Actor, op: PlanOp) -> None:
    payload = op.payload or {}
    if op.op_type == PlanOpType.ENSURE_SOURCE and not payload.get("create"):
        source_id = payload.get("source_id")
        if source_id:
            _require_source_manager(session, actor=actor, source_id=uuid.UUID(str(source_id)))
    if op.op_type == PlanOpType.INGEST_SOURCE_CONTENT:
        source_id = payload.get("source_id")
        if source_id:
            from semantic_memory.repositories.provenance import ProvenanceRepository

            if ProvenanceRepository(session).get_source(uuid.UUID(str(source_id))) is not None:
                _require_source_manager(
                    session, actor=actor, source_id=uuid.UUID(str(source_id))
                )
    if op.op_type in {PlanOpType.SUPERSEDE_STATEMENT, PlanOpType.RETRACT_STATEMENT}:
        source_id = payload.get("source_id")
        managed = payload.get("source_managed") or {}
        managing = managed.get("managing_source_id") if isinstance(managed, dict) else None
        target = source_id or managing
        if target:
            _require_source_manager(session, actor=actor, source_id=uuid.UUID(str(target)))
    if op.op_type == PlanOpType.LEARNING_APPLY:
        for learner_id in learner_ids_from_learning_payload(payload):
            _require_learner_access(actor, learner_id)


def _require_source_manager(session: Session, *, actor: Actor, source_id: uuid.UUID) -> None:
    check = actor_may_manage_source(session, actor_id=actor.id, source_id=source_id)
    if check.ok:
        return
    raise UnauthorizedOperationError(
        check.message or "Actor is not authorized to manage this source",
        details=dict(check.details or {"source_id": str(source_id), "actor_id": str(actor.id)}),
    )


def actor_may_access_learner(actor: Actor, learner_entity_id: uuid.UUID) -> bool:
    """True for admin, the learner:{id} actor, or a configured learning delegate."""
    from semantic_memory.config import get_settings

    caps = {str(item) for item in actor.capabilities}
    if Capability.ADMIN.value in caps:
        return True
    if actor.name == f"learner:{learner_entity_id}":
        return True
    delegates = {str(item) for item in get_settings().learning_delegate_actor_keys}
    return actor.name in delegates


def require_learner_access(actor: Actor, learner_entity_id: uuid.UUID) -> None:
    if actor_may_access_learner(actor, learner_entity_id):
        return
    raise UnauthorizedOperationError(
        "Not authorized for this learner's learning resources",
        details={
            "actor_key": actor.name,
            "learner_entity_id": str(learner_entity_id),
        },
    )


def _require_learner_access(actor: Actor, learner_entity_id: uuid.UUID) -> None:
    require_learner_access(actor, learner_entity_id)
