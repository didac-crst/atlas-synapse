"""Facade for Milestone I prepare/commit lifecycle."""

from __future__ import annotations

import uuid
from sqlalchemy import select
from sqlalchemy.orm import Session

from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models.capabilities import Capability
from semantic_memory.models.enums import (
    CommitPolicy,
    ExecutionMode,
    ExecutionPlanStatus,
)
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.schemas.execution_plans import (
    CommitPlanRequest,
    ExecutionPlanView,
    PlanAssumption,
    PlanBlocker,
    PlanOp,
    PrepareConstructedRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.mutation_plan.commit import CommitEngine
from semantic_memory.services.mutation_plan.prepare import PrepareEngine


class MutationPlanService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._actors = ActorService(session)
        self._prepare = PrepareEngine(session)
        self._commit = CommitEngine(session)

    def prepare_constructed(self, request: PrepareConstructedRequest) -> ExecutionPlanView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)

        existing = self._session.scalar(
            select(ExecutionPlan).where(
                ExecutionPlan.actor_id == actor.id,
                ExecutionPlan.idempotency_key == request.idempotency_key,
            )
        )
        if existing is not None:
            return self._to_view(existing)

        if not request.durable and request.commit_policy == CommitPolicy.EXPLICIT:
            # Ephemeral explicit plans still need a row to commit by id in-process;
            # callers using auto ephemeral prepare+commit keep durable=False.
            pass

        plan = self._prepare.prepare_constructed(request, actor_id=actor.id)
        if (
            plan.status == ExecutionPlanStatus.READY.value
            and request.commit_policy == CommitPolicy.AUTO
        ):
            plan = self._commit.commit(plan, actor_id=actor.id)
        return self._to_view(plan)

    def commit(self, request: CommitPlanRequest) -> ExecutionPlanView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        plan = self._session.get(ExecutionPlan, request.plan_id)
        if plan is None:
            raise ValidationFailedError(
                "Unknown execution plan",
                details={"plan_id": str(request.plan_id)},
            )
        if plan.actor_id != actor.id:
            # Milestone I: same actor; broader recipient rules arrive with notifications.
            raise ValidationFailedError(
                "Plan actor mismatch",
                details={"plan_id": str(request.plan_id)},
            )
        plan = self._commit.commit(plan, actor_id=actor.id)
        return self._to_view(plan)

    def get_plan(self, plan_id: uuid.UUID) -> ExecutionPlanView:
        plan = self._session.get(ExecutionPlan, plan_id)
        if plan is None:
            raise ValidationFailedError(
                "Unknown execution plan",
                details={"plan_id": str(plan_id)},
            )
        return self._to_view(plan)

    def _to_view(self, plan: ExecutionPlan) -> ExecutionPlanView:
        client_id_map = {
            key: uuid.UUID(str(value)) for key, value in (plan.client_id_map_json or {}).items()
        }
        return ExecutionPlanView(
            plan_id=plan.id,
            status=ExecutionPlanStatus(plan.status),
            execution_mode=ExecutionMode(plan.execution_mode),
            commit_policy=CommitPolicy(plan.commit_policy),
            request_id=plan.request_id,
            idempotency_key=plan.idempotency_key,
            ops=[PlanOp.model_validate(item) for item in plan.ops_json],
            assumptions=[PlanAssumption.model_validate(item) for item in plan.assumptions_json],
            assumption_hash=plan.assumption_hash,
            client_id_map=client_id_map,
            blockers=[PlanBlocker.model_validate(item) for item in plan.blockers_json],
            result=dict(plan.result_json or {}),
            error_code=plan.error_code,
            error_message=plan.error_message,
            committed_at=plan.committed_at,
        )
