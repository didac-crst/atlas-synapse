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
    PlanOpType,
)
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.schemas.execution_plans import (
    CommitPlanRequest,
    DiscardPlanRequest,
    ExecutionPlanView,
    PlanAssumption,
    PlanBlocker,
    PlanOp,
    PrepareConstructedRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.mutation_plan.commit import CommitEngine, PlanCommitAudit
from semantic_memory.services.mutation_plan.prepare import PrepareEngine
from semantic_memory.services.notifications import NotificationService


class MutationPlanService:
    def __init__(self, session: Session, settings: Settings | None = None) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._actors = ActorService(session)
        self._prepare = PrepareEngine(session)
        self._commit = CommitEngine(session, settings=self._settings)
        self._notifications = NotificationService(session)

    def prepare_constructed(self, request: PrepareConstructedRequest) -> ExecutionPlanView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._require_prepare_capabilities(actor, request)
        if request.dry_run and request.commit_policy == CommitPolicy.AUTO:
            raise ValidationFailedError(
                "dry_run=true conflicts with commit_policy=auto; "
                "preview stages a READY plan and does not persist knowledge",
                details={
                    "dry_run": True,
                    "commit_policy": request.commit_policy.value,
                },
            )
        if request.dry_run:
            request = request.model_copy(update={"commit_policy": CommitPolicy.EXPLICIT})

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
            plan = self._commit.commit(
                plan,
                actor_id=actor.id,
                audit=PlanCommitAudit(
                    operation_name="execution_plan_auto_commit",
                    request_id=request.request_id,
                    idempotency_key=request.idempotency_key,
                    trace_id=request.trace_id,
                ),
            )
            self._emit_terminal_notification(plan)
        elif plan.status == ExecutionPlanStatus.BLOCKED.value:
            self._notifications.emit_for_plan(
                plan,
                kind=NotificationKind.PLAN_BLOCKED,
                title="Mutation blocked pending clarification",
                body=plan.error_message,
            )
        return self._to_view(plan)

    def resume_blocked_clarification(
        self,
        *,
        actor_key: str,
        blocked_plan_id: uuid.UUID,
        request_id: uuid.UUID,
        idempotency_key: str,
        statement_client_item_id: str,
        subject_entity_id: uuid.UUID | None = None,
        object_entity_id: uuid.UUID | None = None,
        commit_policy: CommitPolicy = CommitPolicy.EXPLICIT,
    ) -> ExecutionPlanView:
        """Resume identity clarification as a **new** prepare. Never mutates READY/BLOCKED plans."""
        actor = self._actors.require_active_actor(actor_key)
        plan = self._session.get(ExecutionPlan, blocked_plan_id)
        if plan is None:
            raise ValidationFailedError(
                "Unknown execution plan",
                details={"plan_id": str(blocked_plan_id)},
            )
        if plan.actor_id != actor.id:
            raise ValidationFailedError(
                "Plan actor mismatch",
                details={"plan_id": str(blocked_plan_id)},
            )
        if plan.status != ExecutionPlanStatus.BLOCKED.value:
            raise ValidationFailedError(
                "Clarification resume requires a BLOCKED plan; READY plans are immutable",
                details={"plan_id": str(blocked_plan_id), "status": plan.status},
            )
        stored = dict(plan.intent_json or {})
        statements = list(stored.get("statements") or [])
        updated = False
        for item in statements:
            if str(item.get("client_item_id")) != statement_client_item_id:
                continue
            if subject_entity_id is not None:
                item["subject"] = None
                item["subject_client_item_id"] = None
                item["subject_entity_id"] = str(subject_entity_id)
            if object_entity_id is not None:
                item["object"] = None
                item["object_client_item_id"] = None
                item["object_entity_id"] = str(object_entity_id)
            updated = True
            break
        if not updated:
            raise ValidationFailedError(
                "Unknown statement client_item_id on blocked plan",
                details={"statement_client_item_id": statement_client_item_id},
            )
        stored["statements"] = statements
        stored["actor_key"] = actor_key
        stored["request_id"] = str(request_id)
        stored["idempotency_key"] = idempotency_key
        stored["commit_policy"] = commit_policy.value
        request = PrepareConstructedRequest.model_validate(stored)
        return self.prepare_constructed(request)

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

        from semantic_memory.services.mutation_plan.authorization import (
            freeze_authorization_assumptions,
            require_plan_authorization,
        )

        actor = self._actors.require_active_actor(actor_key)
        require_plan_authorization(self._session, actor=actor, ops=ops)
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

        assumptions = dedupe_assumptions(
            list(assumptions)
            + freeze_authorization_assumptions(
                self._session, actor_id=actor.id, ops=ops
            )
        )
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
            plan = self._commit.commit(
                plan,
                actor_id=actor.id,
                audit=PlanCommitAudit(
                    operation_name="execution_plan_auto_commit",
                    request_id=request_id,
                    idempotency_key=idempotency_key,
                ),
            )
            self._emit_terminal_notification(plan)
        return self._to_view(plan)

    def commit(self, request: CommitPlanRequest) -> ExecutionPlanView:
        from semantic_memory.services.dry_run import reject_unsupported_dry_run

        reject_unsupported_dry_run(request.dry_run, operation="commit_changes")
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
            from semantic_memory.services.mutation_plan.authorization import (
                require_plan_authorization,
            )

            require_plan_authorization(
                self._session, actor=actor, ops=list(plan.ops_json or [])
            )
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
        if plan.status == ExecutionPlanStatus.READY.value and bool(
            (plan.intent_json or {}).get("dry_run")
        ):
            raise ValidationFailedError(
                "dry-run preview plans cannot be committed; discard the plan "
                "or stage a new explicit plan",
                details={"plan_id": str(request.plan_id), "dry_run": True},
            )
        plan = self._commit.commit(
            plan,
            actor_id=actor.id,
            audit=PlanCommitAudit(
                operation_name="execution_plan_commit",
                request_id=request.request_id,
                idempotency_key=request.idempotency_key,
                trace_id=request.trace_id,
            ),
        )
        self._emit_terminal_notification(plan)
        return self._to_view(plan)

    def discard(self, request: DiscardPlanRequest) -> ExecutionPlanView:
        from semantic_memory.services.dry_run import reject_unsupported_dry_run

        reject_unsupported_dry_run(request.dry_run, operation="discard_changes")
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
        if plan.status == ExecutionPlanStatus.DISCARDED.value:
            return self._to_view(plan)
        if plan.status == ExecutionPlanStatus.COMMITTED.value:
            raise ValidationFailedError(
                "Committed plans cannot be discarded",
                details={"plan_id": str(request.plan_id), "status": plan.status},
            )
        if plan.status not in {
            ExecutionPlanStatus.ACCEPTED.value,
            ExecutionPlanStatus.BLOCKED.value,
            ExecutionPlanStatus.READY.value,
            ExecutionPlanStatus.STALE.value,
            ExecutionPlanStatus.FAILED.value,
        }:
            raise ValidationFailedError(
                f"Plan cannot be discarded (status={plan.status})",
                details={"plan_id": str(request.plan_id), "status": plan.status},
            )
        plan.status = ExecutionPlanStatus.DISCARDED.value
        self._session.flush()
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
            "supersedes",
            "retracts",
            "ontology_applies",
            "sources",
            "source_contents",
            "evidence",
            "merges",
            "aliases",
            "supersession_repairs",
            "time_events",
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

    def _require_prepare_capabilities(
        self, actor: object, request: PrepareConstructedRequest
    ) -> None:
        has_knowledge = bool(
            request.entities
            or request.statements
            or request.supersedes
            or request.retracts
            or request.sources
            or request.source_contents
            or request.evidence
            or request.merges
            or request.aliases
            or request.supersession_repairs
            or request.time_events
        )
        has_ontology = bool(request.ontology_applies)
        if has_knowledge:
            self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        if has_ontology:
            self._actors.require_capability(actor, Capability.ONTOLOGY_APPLY)
        if not has_knowledge and not has_ontology:
            self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)

    def _require_commit_capabilities(self, actor: object, plan: ExecutionPlan) -> None:
        op_types = {
            str(raw.get("op_type"))
            for raw in (plan.ops_json or [])
            if isinstance(raw, dict)
        }
        knowledge_ops = {
            PlanOpType.CREATE_ENTITY.value,
            PlanOpType.ASSERT_STATEMENT.value,
            PlanOpType.SUPERSEDE_STATEMENT.value,
            PlanOpType.RETRACT_STATEMENT.value,
            PlanOpType.UPSERT_TIME_EVENT.value,
            PlanOpType.DELETE_TIME_EVENT.value,
            PlanOpType.LEARNING_APPLY.value,
            PlanOpType.ENSURE_SOURCE.value,
            PlanOpType.INGEST_SOURCE_CONTENT.value,
            PlanOpType.ADD_EVIDENCE.value,
            PlanOpType.MERGE_ENTITY.value,
            PlanOpType.ADD_ENTITY_ALIAS.value,
            PlanOpType.REPAIR_SUPERSESSION_INTEGRITY.value,
        }
        if op_types & knowledge_ops:
            self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        if PlanOpType.APPLY_ONTOLOGY_PROPOSAL.value in op_types:
            self._actors.require_capability(actor, Capability.ONTOLOGY_APPLY)
        if not op_types:
            self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)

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
            preview=self._preview(plan),
        )

    def _preview(self, plan: ExecutionPlan) -> dict:
        ops = list(plan.ops_json or [])
        required: list[str] = []
        implicit: list[dict] = []
        anticipated: list[dict] = []
        from semantic_memory.services.mutation_plan.authorization import (
            OP_REQUIRED_CAPABILITY,
        )

        for raw in ops:
            if not isinstance(raw, dict):
                continue
            op_type = str(raw.get("op_type"))
            cap = OP_REQUIRED_CAPABILITY.get(op_type)
            if cap is not None and cap.value not in required:
                required.append(cap.value)
            payload = dict(raw.get("payload") or {})
            anticipated.append(
                {
                    "op_type": op_type,
                    "client_item_id": raw.get("client_item_id"),
                    "payload": payload,
                }
            )
            client_item_id = str(raw.get("client_item_id") or "")
            if op_type == PlanOpType.CREATE_ENTITY.value and client_item_id.startswith(
                "nested:"
            ):
                implicit.append(
                    {
                        "kind": "nested_entity_create",
                        "client_item_id": client_item_id,
                        "canonical_name": payload.get("canonical_name"),
                    }
                )
            if op_type == PlanOpType.MERGE_ENTITY.value:
                implicit.append(
                    {
                        "kind": "adr007_statement_rewrite",
                        "source_entity_id": payload.get("source_entity_id"),
                        "target_entity_id": payload.get("target_entity_id"),
                        "statement_rewrites": payload.get("statement_rewrites") or [],
                        "alias_transfers": payload.get("alias_transfers") or [],
                    }
                )
        return {
            "status": plan.status,
            "initiating_actor_id": str(plan.actor_id),
            "required_capabilities": required,
            "anticipated_changes": anticipated,
            "implicit_writes": implicit,
            "assumption_hash": plan.assumption_hash,
        }
