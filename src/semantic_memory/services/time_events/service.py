"""TimeEvents service — reads + thin upsert/delete via prepare/commit."""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from datetime import UTC, datetime

from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models.capabilities import Capability
from semantic_memory.models.enums import CommitPolicy, ExecutionPlanStatus, TimeEventPrecision
from semantic_memory.repositories.time_events import TimeEventRepository
from semantic_memory.schemas.dry_run import OperationMode
from semantic_memory.schemas.execution_plans import PlanTimeEventIntent, PrepareConstructedRequest
from semantic_memory.schemas.time_events import (
    DeleteTimeEventRequest,
    GetTimeEventRequest,
    ListTimeEventsRequest,
    TimeEventView,
    UpsertTimeEventRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.services.time_events.bounds import normalize_occurrence


class TimeEventService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._actors = ActorService(session)
        self._repo = TimeEventRepository(session)
        self._plans = MutationPlanService(session)

    def upsert(self, request: UpsertTimeEventRequest) -> TimeEventView:
        intent = PlanTimeEventIntent(
            client_item_id="te-1",
            time_event_id=request.time_event_id,
            title=request.title,
            description=request.description,
            precision=request.precision,
            start_at=request.start_at,
            end_at=request.end_at,
            year=request.year,
            month=request.month,
            day=request.day,
            timezone=request.timezone,
            entity_ids=list(request.entity_ids),
            entity_client_item_ids=list(request.entity_client_item_ids),
            source_id=request.source_id,
            expected_updated_at=request.expected_updated_at,
            delete=False,
        )
        view = self._plans.prepare_constructed(
            PrepareConstructedRequest(
                actor_key=request.actor_key,
                request_id=request.request_id,
                idempotency_key=request.idempotency_key,
                trace_id=request.trace_id,
                dry_run=request.dry_run,
                commit_policy=(
                    CommitPolicy.EXPLICIT if request.dry_run else CommitPolicy.AUTO
                ),
                time_events=[intent],
            )
        )
        if request.dry_run:
            if view.status != ExecutionPlanStatus.READY:
                raise ValidationFailedError(
                    view.error_message or "TimeEvent dry-run did not become READY",
                    details={
                        "plan_id": str(view.plan_id),
                        "status": view.status.value,
                        "error_code": view.error_code,
                        "blockers": [b.model_dump(mode="json") for b in view.blockers],
                    },
                )
            return self._dry_run_preview(request, view.plan_id, view.client_id_map.get("te-1"))
        if view.status != ExecutionPlanStatus.COMMITTED:
            raise ValidationFailedError(
                view.error_message or "TimeEvent upsert did not commit",
                details={
                    "plan_id": str(view.plan_id),
                    "status": view.status.value,
                    "error_code": view.error_code,
                    "blockers": [b.model_dump(mode="json") for b in view.blockers],
                },
            )
        time_event_id = view.client_id_map.get("te-1")
        if time_event_id is None and view.result.get("upserted_time_event_ids"):
            time_event_id = uuid.UUID(str(view.result["upserted_time_event_ids"][0]))
        if time_event_id is None:
            raise ValidationFailedError(
                "TimeEvent upsert missing id in plan result",
                details={"plan_id": str(view.plan_id)},
            )
        return self.get(
            GetTimeEventRequest(actor_key=request.actor_key, time_event_id=time_event_id)
        )

    def delete(self, request: DeleteTimeEventRequest) -> dict[str, object]:
        view = self._plans.prepare_constructed(
            PrepareConstructedRequest(
                actor_key=request.actor_key,
                request_id=request.request_id,
                idempotency_key=request.idempotency_key,
                trace_id=request.trace_id,
                dry_run=request.dry_run,
                commit_policy=(
                    CommitPolicy.EXPLICIT if request.dry_run else CommitPolicy.AUTO
                ),
                time_events=[
                    PlanTimeEventIntent(
                        client_item_id="te-del",
                        time_event_id=request.time_event_id,
                        expected_updated_at=request.expected_updated_at,
                        delete=True,
                    )
                ],
            )
        )
        if request.dry_run:
            if view.status != ExecutionPlanStatus.READY:
                raise ValidationFailedError(
                    view.error_message or "TimeEvent dry-run delete did not become READY",
                    details={
                        "plan_id": str(view.plan_id),
                        "status": view.status.value,
                        "error_code": view.error_code,
                    },
                )
            return {
                "deleted": False,
                "dry_run": True,
                "operation_mode": OperationMode.DRY_RUN.value,
                "would_persist": True,
                "plan_id": str(view.plan_id),
            }
        if view.status != ExecutionPlanStatus.COMMITTED:
            raise ValidationFailedError(
                view.error_message or "TimeEvent delete did not commit",
                details={
                    "plan_id": str(view.plan_id),
                    "status": view.status.value,
                    "error_code": view.error_code,
                    "blockers": [b.model_dump(mode="json") for b in view.blockers],
                },
            )
        return {"deleted": True, "dry_run": False}

    def get(self, request: GetTimeEventRequest) -> TimeEventView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_READ)
        row = self._repo.get(request.time_event_id)
        if row is None:
            raise ValidationFailedError(
                "Unknown TimeEvent",
                details={"time_event_id": str(request.time_event_id)},
            )
        return self._to_view(row)

    def list(self, request: ListTimeEventsRequest) -> list[TimeEventView]:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_READ)
        rows = self._repo.query(
            entity_id=request.entity_id,
            window_start=request.window_start,
            window_end=request.window_end,
            limit=request.limit,
            offset=request.offset,
            after_start_at=request.after_start_at,
            after_id=request.after_id,
        )
        return [self._to_view(row) for row in rows]

    def _dry_run_preview(
        self,
        request: UpsertTimeEventRequest,
        plan_id: uuid.UUID,
        planned_id: uuid.UUID | None,
    ) -> TimeEventView:
        actor = self._actors.require_active_actor(request.actor_key)
        bounds = normalize_occurrence(
            precision=request.precision,
            start_at=request.start_at,
            end_at=request.end_at,
            year=request.year,
            month=request.month,
            day=request.day,
            timezone=request.timezone,
        )
        now = datetime.now(UTC)
        time_event_id = request.time_event_id or planned_id or uuid.uuid4()
        return TimeEventView(
            time_event_id=time_event_id,
            title=request.title,
            description=request.description,
            precision=request.precision,
            start_at=bounds.start_at,
            end_at=bounds.end_at,
            entity_ids=list(request.entity_ids),
            source_id=request.source_id,
            created_by_actor_id=actor.id,
            updated_by_actor_id=actor.id,
            created_at=now,
            updated_at=now,
            dry_run=True,
            operation_mode=OperationMode.DRY_RUN,
            would_persist=True,
            plan_id=plan_id,
        )

    def _to_view(self, row) -> TimeEventView:
        return TimeEventView(
            time_event_id=row.id,
            title=row.title,
            description=row.description,
            precision=TimeEventPrecision(row.precision),
            start_at=row.start_at,
            end_at=row.end_at,
            entity_ids=self._repo.list_entity_ids(row.id),
            source_id=row.source_id,
            created_by_actor_id=row.created_by_actor_id,
            updated_by_actor_id=row.updated_by_actor_id,
            created_at=row.created_at,
            updated_at=row.updated_at,
        )
