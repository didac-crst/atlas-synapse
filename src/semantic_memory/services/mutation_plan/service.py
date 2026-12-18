"""Facade for Milestone I prepare/commit lifecycle."""

from __future__ import annotations

import json
import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from semantic_memory.exceptions import (
    IdempotencyKeyReusedError,
    UnauthorizedOperationError,
    ValidationFailedError,
)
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

# Async worker lands in Milestone J. Accepting async before then would mislead callers.
_ASYNC_ENABLED = False


class MutationPlanService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._actors = ActorService(session)
        self._prepare = PrepareEngine(session)
        self._commit = CommitEngine(session)

    def prepare_constructed(self, request: PrepareConstructedRequest) -> ExecutionPlanView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)

        if request.execution_mode == ExecutionMode.ASYNC and not _ASYNC_ENABLED:
            raise ValidationFailedError(
                "execution_mode=async is not available until the durable worker "
                "(Milestone J) is enabled",
                details={"execution_mode": request.execution_mode.value},
            )

        existing = self._session.scalar(
            select(ExecutionPlan).where(
                ExecutionPlan.actor_id == actor.id,
                ExecutionPlan.idempotency_key == request.idempotency_key,
            )
        )
        if existing is not None:
            if not self._same_prepare_intent(existing, request):
                raise IdempotencyKeyReusedError(
                    "Idempotency key reused with a different prepare payload",
                    details={
                        "idempotency_key": request.idempotency_key,
                        "plan_id": str(existing.id),
                    },
                )
            return self._to_view(existing)

        plan = self._prepare.prepare_constructed(request, actor_id=actor.id)
        if (
            plan.status == ExecutionPlanStatus.READY.value
            and request.commit_policy == CommitPolicy.AUTO
        ):
            plan = self._commit.commit(plan, actor_id=actor.id)
        return self._to_view(plan)

    def commit(self, request: CommitPlanRequest) -> ExecutionPlanView:
        actor = self._actors.require_active_actor(request.actor_key)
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
        try:
            self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        except UnauthorizedOperationError as exc:
            if plan.status == ExecutionPlanStatus.READY.value:
                plan.status = ExecutionPlanStatus.FAILED.value
                plan.error_code = exc.error_code
                plan.error_message = exc.message
                plan.result_json = {"details": exc.details}
                self._session.flush()
                return self._to_view(plan)
            raise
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

    def reject_ready_plan_mutation(self, plan_id: uuid.UUID) -> None:
        """Application-level READY immutability guard (ops/assumptions/intent)."""
        plan = self._session.get(ExecutionPlan, plan_id)
        if plan is None:
            raise ValidationFailedError(
                "Unknown execution plan",
                details={"plan_id": str(plan_id)},
            )
        if plan.status in {
            ExecutionPlanStatus.READY.value,
            ExecutionPlanStatus.COMMITTING.value,
            ExecutionPlanStatus.COMMITTED.value,
            ExecutionPlanStatus.STALE.value,
            ExecutionPlanStatus.FAILED.value,
        }:
            raise ValidationFailedError(
                "Execution plan is immutable after prepare completes",
                details={"plan_id": str(plan_id), "status": plan.status},
            )

    def _same_prepare_intent(
        self, existing: ExecutionPlan, request: PrepareConstructedRequest
    ) -> bool:
        stored = existing.intent_json or {}
        incoming = request.model_dump(mode="json")
        # Compare semantic prepare payload; ignore request_id which is per-call.
        for key in ("entities", "statements", "execution_mode", "commit_policy", "durable"):
            if json.dumps(stored.get(key), sort_keys=True, default=str) != json.dumps(
                incoming.get(key), sort_keys=True, default=str
            ):
                return False
        return True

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
