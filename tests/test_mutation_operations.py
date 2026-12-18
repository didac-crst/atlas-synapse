"""Milestone J: durable worker, notifications, backpressure, crash recovery."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from semantic_memory.config import Settings
from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models import ActorType, Entity
from semantic_memory.models.enums import (
    CommitPolicy,
    ExecutionMode,
    ExecutionPlanStatus,
    NotificationKind,
)
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.models.notifications import Notification
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.execution_plans import (
    CommitPlanRequest,
    PlanEntityIntent,
    PrepareConstructedRequest,
)
from semantic_memory.schemas.notifications import (
    AcknowledgeNotificationsRequest,
    ListNotificationsRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.services.mutation_worker import MutationWorker
from semantic_memory.services.notifications import NotificationService
import pytest


def _ensure_actor(session: Session, key: str) -> None:
    ActorService(session).ensure(ActorEnsureRequest(key=key, actor_type=ActorType.AGENT))


def test_async_accept_then_worker_auto_commits(db_session: Session) -> None:
    _ensure_actor(db_session, "writer")
    _ensure_actor(db_session, "trim")
    service = MutationPlanService(db_session)
    accepted = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            execution_mode=ExecutionMode.ASYNC,
            commit_policy=CommitPolicy.AUTO,
            recipient_actor_key="trim",
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=f"Async Doc {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
        )
    )
    assert accepted.status == ExecutionPlanStatus.ACCEPTED
    assert accepted.ops == []

    worker = MutationWorker(db_session, worker_id="test-worker-1")
    processed = worker.run_once()
    assert processed == [accepted.plan_id]

    plan = service.get_plan(accepted.plan_id)
    assert plan.status == ExecutionPlanStatus.COMMITTED
    entity_id = uuid.UUID(plan.result["created_entity_ids"][0])
    assert db_session.get(Entity, entity_id) is not None

    notes = NotificationService(db_session).list_for_actor(
        ListNotificationsRequest(actor_key="trim", unread_only=True)
    )
    assert notes
    assert notes[0].kind == NotificationKind.PLAN_COMMITTED
    assert notes[0].initiated_by_actor_id != notes[0].recipient_actor_id
    assert notes[0].plan_id == accepted.plan_id


def test_async_idempotent_resubmit(db_session: Session) -> None:
    _ensure_actor(db_session, "writer")
    service = MutationPlanService(db_session)
    key = f"async-idem-{uuid.uuid4().hex[:8]}"
    req = PrepareConstructedRequest(
        actor_key="writer",
        request_id=uuid.uuid4(),
        idempotency_key=key,
        execution_mode=ExecutionMode.ASYNC,
        commit_policy=CommitPolicy.AUTO,
        entities=[
            PlanEntityIntent(
                client_item_id="e1",
                canonical_name="Async Idem Doc",
                class_key="Document",
            )
        ],
    )
    first = service.prepare_constructed(req)
    second = service.prepare_constructed(req)
    assert first.plan_id == second.plan_id
    assert first.status == second.status == ExecutionPlanStatus.ACCEPTED


def test_backpressure_rejects_when_queue_full(db_session: Session) -> None:
    _ensure_actor(db_session, "writer")
    settings = Settings(MUTATION_QUEUE_MAX_ACCEPTED=1)
    service = MutationPlanService(db_session, settings=settings)
    service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            execution_mode=ExecutionMode.ASYNC,
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=f"Queue1 {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
        )
    )
    with pytest.raises(ValidationFailedError, match="queue is at capacity"):
        service.prepare_constructed(
            PrepareConstructedRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                execution_mode=ExecutionMode.ASYNC,
                commit_policy=CommitPolicy.AUTO,
                entities=[
                    PlanEntityIntent(
                        client_item_id="e1",
                        canonical_name=f"Queue2 {uuid.uuid4().hex[:8]}",
                        class_key="Document",
                    )
                ],
            )
        )


def test_expired_lease_reclaimed_and_committed(db_session: Session) -> None:
    _ensure_actor(db_session, "writer")
    service = MutationPlanService(db_session)
    accepted = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            execution_mode=ExecutionMode.ASYNC,
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=f"Lease Recover {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
        )
    )
    plan = db_session.get(ExecutionPlan, accepted.plan_id)
    assert plan is not None
    # Simulate a crashed worker that prepared then died while committing.
    request = PrepareConstructedRequest.model_validate(plan.intent_json)
    from semantic_memory.services.mutation_plan.prepare import PrepareEngine

    PrepareEngine(db_session).prepare_constructed(
        request, actor_id=plan.actor_id, plan=plan
    )
    plan.status = ExecutionPlanStatus.COMMITTING.value
    plan.lease_owner = "dead-worker"
    plan.lease_expires_at = datetime.now(UTC) - timedelta(seconds=30)
    plan.attempt_count = 1
    db_session.flush()

    worker = MutationWorker(db_session, worker_id="reclaimer")
    worker.run_once()
    view = service.get_plan(accepted.plan_id)
    assert view.status == ExecutionPlanStatus.COMMITTED


def test_sync_commit_notification_atomic(db_session: Session) -> None:
    _ensure_actor(db_session, "writer")
    service = MutationPlanService(db_session)
    prepared = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=f"Notify Sync {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
        )
    )
    committed = service.commit(
        CommitPlanRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            plan_id=prepared.plan_id,
        )
    )
    assert committed.status == ExecutionPlanStatus.COMMITTED
    count = db_session.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.plan_id == prepared.plan_id)
    )
    assert count == 1


def test_inbox_delegate_required_for_cross_actor_read(db_session: Session) -> None:
    _ensure_actor(db_session, "writer")
    _ensure_actor(db_session, "trim")
    service = MutationPlanService(db_session)
    service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            recipient_actor_key="trim",
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=f"Authz Inbox {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
        )
    )
    inbox = NotificationService(db_session)
    with pytest.raises(Exception, match="Not authorized"):
        inbox.list_for_actor(
            ListNotificationsRequest(
                actor_key="writer",
                recipient_actor_key="trim",
                unread_only=True,
            )
        )
    # Delegate Trim (self) can read; configure writer as delegate for cross-read.
    from semantic_memory.config import Settings

    delegated = NotificationService(
        db_session, settings=Settings(NOTIFICATION_INBOX_DELEGATE_KEYS=["writer"])
    )
    notes = delegated.list_for_actor(
        ListNotificationsRequest(
            actor_key="writer",
            recipient_actor_key="trim",
            unread_only=True,
        )
    )
    assert len(notes) == 1


def test_acknowledge_notification(db_session: Session) -> None:
    _ensure_actor(db_session, "writer")
    _ensure_actor(db_session, "trim")
    service = MutationPlanService(db_session)
    result = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            recipient_actor_key="trim",
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=f"Ack Doc {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
        )
    )
    assert result.status == ExecutionPlanStatus.COMMITTED
    inbox = NotificationService(db_session)
    notes = inbox.list_for_actor(
        ListNotificationsRequest(actor_key="trim", unread_only=True)
    )
    assert len(notes) == 1
    acked = inbox.acknowledge(
        AcknowledgeNotificationsRequest(
            actor_key="trim",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            notification_ids=[notes[0].notification_id],
        )
    )
    assert acked == 1
    unread = inbox.list_for_actor(
        ListNotificationsRequest(actor_key="trim", unread_only=True)
    )
    assert unread == []
