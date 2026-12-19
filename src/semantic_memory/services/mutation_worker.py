"""PostgreSQL-backed mutation worker (Milestone J / ADR-013)."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.orm import Session

from semantic_memory.config import Settings, get_settings
from semantic_memory.models.enums import (
    CommitPolicy,
    ExecutionPlanStatus,
    NotificationKind,
)
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.schemas.execution_plans import PrepareConstructedRequest
from semantic_memory.services.mutation_plan.commit import CommitEngine
from semantic_memory.services.mutation_plan.prepare import PrepareEngine
from semantic_memory.services.notifications import NotificationService

logger = logging.getLogger(__name__)


class MutationWorker:
    """Claims accepted/leased plans with SKIP LOCKED and advances them."""

    def __init__(
        self,
        session: Session,
        *,
        worker_id: str | None = None,
        settings: Settings | None = None,
    ) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self.worker_id = worker_id or f"worker-{uuid.uuid4().hex[:8]}"
        self._prepare = PrepareEngine(session)
        self._commit = CommitEngine(session)
        self._notifications = NotificationService(session)

    def run_once(self, *, limit: int = 1) -> list[uuid.UUID]:
        processed: list[uuid.UUID] = []
        for _ in range(max(1, limit)):
            plan = self.claim_next()
            if plan is None:
                break
            self.process_claimed(plan)
            processed.append(plan.id)
        return processed

    def claim_next(self) -> ExecutionPlan | None:
        now = datetime.now(UTC)
        lease_until = now + timedelta(seconds=self._settings.mutation_worker_lease_seconds)
        # SKIP LOCKED: concurrent workers do not block each other.
        row = self._session.execute(
            text(
                """
                SELECT id
                FROM execution_plan
                WHERE status = :accepted
                   OR (
                        status IN (:preparing, :ready, :committing)
                    AND execution_mode = 'async'
                    AND lease_expires_at IS NOT NULL
                    AND lease_expires_at < :now
                   )
                ORDER BY accepted_at NULLS LAST, created_at
                FOR UPDATE SKIP LOCKED
                LIMIT 1
                """
            ),
            {
                "accepted": ExecutionPlanStatus.ACCEPTED.value,
                "preparing": ExecutionPlanStatus.PREPARING.value,
                "ready": ExecutionPlanStatus.READY.value,
                "committing": ExecutionPlanStatus.COMMITTING.value,
                "now": now,
            },
        ).first()
        if row is None:
            return None
        plan = self._session.get(ExecutionPlan, row[0])
        if plan is None:
            return None
        if plan.attempt_count >= self._settings.mutation_worker_max_attempts:
            plan.status = ExecutionPlanStatus.FAILED.value
            plan.error_code = "MAX_ATTEMPTS_EXCEEDED"
            plan.error_message = "Mutation worker exceeded max attempts"
            plan.lease_owner = None
            plan.lease_expires_at = None
            self._notifications.emit_for_plan(
                plan,
                kind=NotificationKind.PLAN_FAILED,
                title="Mutation failed after max attempts",
                body=plan.error_message,
            )
            self._session.flush()
            return None
        plan.lease_owner = self.worker_id
        plan.lease_expires_at = lease_until
        plan.attempt_count = int(plan.attempt_count or 0) + 1
        self._session.flush()
        return plan

    def process_claimed(self, plan: ExecutionPlan) -> ExecutionPlan:
        try:
            # Crash recovery: a leased COMMITTING plan had its apply savepoint
            # rolled back; return to READY and retry commit.
            if plan.status == ExecutionPlanStatus.COMMITTING.value:
                plan.status = ExecutionPlanStatus.READY.value
                self._session.flush()

            if plan.status in {
                ExecutionPlanStatus.ACCEPTED.value,
                ExecutionPlanStatus.PREPARING.value,
            }:
                request = PrepareConstructedRequest.model_validate(plan.intent_json)
                plan = self._prepare.prepare_constructed(
                    request, actor_id=plan.actor_id, plan=plan
                )
                if plan.status == ExecutionPlanStatus.BLOCKED.value:
                    self._clear_lease(plan)
                    self._notifications.emit_for_plan(
                        plan,
                        kind=NotificationKind.PLAN_BLOCKED,
                        title="Mutation blocked pending clarification",
                        body=plan.error_message,
                    )
                    self._session.flush()
                    return plan

            if plan.status == ExecutionPlanStatus.READY.value:
                if plan.commit_policy == CommitPolicy.AUTO.value:
                    from semantic_memory.services.mutation_plan.commit import PlanCommitAudit

                    plan = self._commit.commit(
                        plan,
                        actor_id=plan.actor_id,
                        audit=PlanCommitAudit(
                            operation_name="execution_plan_worker_commit",
                            request_id=plan.request_id,
                            idempotency_key=plan.idempotency_key,
                        ),
                    )
                    self._notify_terminal(plan)
                else:
                    # Explicit async: READY waits for a later commit call.
                    self._clear_lease(plan)
                    self._session.flush()
                    return plan

            if plan.status in {
                ExecutionPlanStatus.COMMITTED.value,
                ExecutionPlanStatus.STALE.value,
                ExecutionPlanStatus.FAILED.value,
            }:
                self._clear_lease(plan)
                self._notify_terminal(plan, only_if_absent=True)

            self._session.flush()
            return plan
        except Exception as exc:  # noqa: BLE001 — leave lease for reclaim
            logger.exception("mutation worker failed plan=%s", plan.id)
            plan.error_code = "WORKER_EXCEPTION"
            plan.error_message = str(exc)
            if plan.status == ExecutionPlanStatus.COMMITTING.value:
                if plan.ops_json:
                    plan.status = ExecutionPlanStatus.READY.value
                else:
                    plan.status = ExecutionPlanStatus.FAILED.value
            plan.lease_expires_at = datetime.now(UTC) - timedelta(seconds=1)
            self._session.flush()
            raise

    def _notify_terminal(
        self, plan: ExecutionPlan, *, only_if_absent: bool = False
    ) -> None:
        if only_if_absent:
            existing = self._session.scalar(
                select(ExecutionPlan.id).where(ExecutionPlan.id == plan.id)
            )
            # Check notification existence by plan_id
            from semantic_memory.models.notifications import Notification

            found = self._session.scalar(
                select(Notification.id).where(Notification.plan_id == plan.id).limit(1)
            )
            if found is not None:
                return
            _ = existing

        if plan.status == ExecutionPlanStatus.COMMITTED.value:
            kind = NotificationKind.PLAN_COMMITTED
            title = "Mutation committed"
        elif plan.status == ExecutionPlanStatus.STALE.value:
            kind = NotificationKind.PLAN_STALE
            title = "Mutation went stale"
        elif plan.status == ExecutionPlanStatus.FAILED.value:
            if plan.error_code == "UNAUTHORIZED_OPERATION":
                kind = NotificationKind.PLAN_UNAUTHORIZED
                title = "Mutation unauthorized"
            else:
                kind = NotificationKind.PLAN_FAILED
                title = "Mutation failed"
        else:
            return
        self._notifications.emit_for_plan(
            plan, kind=kind, title=title, body=plan.error_message
        )

    def _clear_lease(self, plan: ExecutionPlan) -> None:
        plan.lease_owner = None
        plan.lease_expires_at = None
