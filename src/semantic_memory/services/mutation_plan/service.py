"""Facade for prepare/commit lifecycle (Milestones I–J)."""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from semantic_memory.config import Settings, get_settings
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
    NotificationKind,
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
from semantic_memory.services.notifications import NotificationService


class MutationPlanService:
    def __init__(self, session: Session, settings: Settings | None = None) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._actors = ActorService(session)
        self._prepare = PrepareEngine(session)
        self._commit = CommitEngine(session)
        self._notifications = NotificationService(session)

    def prepare_constructed(self, request: PrepareConstructedRequest) -> ExecutionPlanView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)

        if request.execution_mode == ExecutionMode.ASYNC and not self._settings.mutation_worker_enabled:
            raise ValidationFailedError(
                "execution_mode=async is not available because the durable worker "
                "is disabled",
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

        recipient_id = self._resolve_recipient_id(request, actor_id=actor.id)

        if request.execution_mode == ExecutionMode.ASYNC:
            self._enforce_backpressure()
            plan = ExecutionPlan(
                actor_id=actor.id,
                recipient_actor_id=recipient_id,
                request_id=request.request_id,
                idempotency_key=request.idempotency_key,
                status=ExecutionPlanStatus.ACCEPTED.value,
                execution_mode=ExecutionMode.ASYNC.value,
                commit_policy=request.commit_policy.value,
                intent_json=request.model_dump(mode="json"),
                accepted_at=datetime.now(UTC),
            )
            self._session.add(plan)
            self._session.flush()
            return self._to_view(plan)

        plan = self._prepare.prepare_constructed(request, actor_id=actor.id)
        plan.recipient_actor_id = recipient_id
        self._session.flush()
        if (
            plan.status == ExecutionPlanStatus.READY.value
            and request.commit_policy == CommitPolicy.AUTO
        ):
            plan = self._commit.commit(plan, actor_id=actor.id)
            self._emit_terminal_notification(plan)
        elif plan.status == ExecutionPlanStatus.BLOCKED.value:
            self._notifications.emit_for_plan(
                plan,
                kind=NotificationKind.PLAN_BLOCKED,
                title="Mutation blocked pending clarification",
                body=plan.error_message,
            )
        return self._to_view(plan)

    def submit_prepared(
        self,
        *,
        actor_key: str,
        request_id: uuid.UUID,
        idempotency_key: str,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        client_id_map: dict[str, uuid.UUID],
        intent_json: dict,
        commit_policy: CommitPolicy = CommitPolicy.AUTO,
        trace_id: str | None = None,
        durable: bool = True,
    ) -> ExecutionPlanView:
        """Accept domain-prepared ops (Learning) and auto-commit when READY."""
        from semantic_memory.services.mutation_plan.assumptions import (
            assumption_hash,
            dedupe_assumptions,
        )

        actor = self._actors.require_active_actor(actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        _ = trace_id
        _ = durable

        existing = self._session.scalar(
            select(ExecutionPlan).where(
                ExecutionPlan.actor_id == actor.id,
                ExecutionPlan.idempotency_key == idempotency_key,
            )
        )
        if existing is not None:
            stored = existing.intent_json or {}
            if json.dumps(stored, sort_keys=True, default=str) != json.dumps(
                intent_json, sort_keys=True, default=str
            ):
                raise IdempotencyKeyReusedError(
                    "Idempotency key reused with a different prepare payload",
                    details={
                        "idempotency_key": idempotency_key,
                        "plan_id": str(existing.id),
                    },
                )
            return self._to_view(existing)

        assumptions = dedupe_assumptions(assumptions)
        plan = ExecutionPlan(
            actor_id=actor.id,
            recipient_actor_id=actor.id,
            request_id=request_id,
            idempotency_key=idempotency_key,
            status=ExecutionPlanStatus.READY.value,
            execution_mode=ExecutionMode.SYNC.value,
            commit_policy=commit_policy.value,
            ops_json=[op.model_dump(mode="json") for op in ops],
            assumptions_json=[a.model_dump(mode="json") for a in assumptions],
            assumption_hash=assumption_hash(assumptions),
            client_id_map_json={k: str(v) for k, v in client_id_map.items()},
            blockers_json=[],
            intent_json=intent_json,
        )
        self._session.add(plan)
        self._session.flush()
        if commit_policy == CommitPolicy.AUTO:
            plan = self._commit.commit(plan, actor_id=actor.id)
            self._emit_terminal_notification(plan)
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
                self._notifications.emit_for_plan(
                    plan,
                    kind=NotificationKind.PLAN_UNAUTHORIZED,
                    title="Mutation unauthorized",
                    body=exc.message,
                )
                self._session.flush()
                return self._to_view(plan)
            raise
        plan = self._commit.commit(plan, actor_id=actor.id)
        self._emit_terminal_notification(plan)
        return self._to_view(plan)

    def get_plan(self, plan_id: uuid.UUID) -> ExecutionPlanView:
        plan = self._session.get(ExecutionPlan, plan_id)
        if plan is None:
            raise ValidationFailedError(
                "Unknown execution plan",
                details={"plan_id": str(plan_id)},
            )
        return self._to_view(plan)

    def _emit_terminal_notification(self, plan: ExecutionPlan) -> None:
        if plan.status == ExecutionPlanStatus.COMMITTED.value:
            self._notifications.emit_for_plan(
                plan,
                kind=NotificationKind.PLAN_COMMITTED,
                title="Mutation committed",
            )
        elif plan.status == ExecutionPlanStatus.STALE.value:
            self._notifications.emit_for_plan(
                plan,
                kind=NotificationKind.PLAN_STALE,
                title="Mutation went stale",
                body=plan.error_message,
            )
        elif plan.status == ExecutionPlanStatus.FAILED.value:
            kind = (
                NotificationKind.PLAN_UNAUTHORIZED
                if plan.error_code == "UNAUTHORIZED_OPERATION"
                else NotificationKind.PLAN_FAILED
            )
            self._notifications.emit_for_plan(
                plan,
                kind=kind,
                title="Mutation failed",
                body=plan.error_message,
            )

    def _enforce_backpressure(self) -> None:
        queued = self._session.scalar(
            select(func.count())
            .select_from(ExecutionPlan)
            .where(
                ExecutionPlan.status.in_(
                    [
                        ExecutionPlanStatus.ACCEPTED.value,
                        ExecutionPlanStatus.PREPARING.value,
                        ExecutionPlanStatus.COMMITTING.value,
                    ]
                )
            )
        )
        if queued is not None and queued >= self._settings.mutation_queue_max_accepted:
            raise ValidationFailedError(
                "Mutation queue is at capacity; retry later",
                details={
                    "queued": queued,
                    "limit": self._settings.mutation_queue_max_accepted,
                    "retry_after_seconds": self._settings.mutation_worker_lease_seconds,
                },
            )

    def _resolve_recipient_id(
        self, request: PrepareConstructedRequest, *, actor_id: uuid.UUID
    ) -> uuid.UUID:
        recipient_key = getattr(request, "recipient_actor_key", None)
        if recipient_key:
            return self._actors.require_active_actor(recipient_key).id
        default_key = self._settings.mutation_default_notification_recipient_key
        if default_key:
            found = self._actors.find_by_key(default_key)
            if found is not None:
                return found.id
        return actor_id

    def _same_prepare_intent(
        self, existing: ExecutionPlan, request: PrepareConstructedRequest
    ) -> bool:
        stored = existing.intent_json or {}
        incoming = request.model_dump(mode="json")
        for key in (
            "entities",
            "statements",
            "execution_mode",
            "commit_policy",
            "durable",
            "recipient_actor_key",
        ):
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
