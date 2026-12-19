"""HTTP API for execution plans and notifications (Milestone J)."""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from semantic_memory.api.transactions import run_audited_mutation
from semantic_memory.db import get_db_session
from semantic_memory.schemas.execution_plans import (
    CommitPlanRequest,
    DiscardPlanRequest,
    ExecutionPlanView,
    PrepareConstructedRequest,
)
from semantic_memory.schemas.notifications import (
    AcknowledgeNotificationsRequest,
    ListNotificationsRequest,
    NotificationView,
)
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.services.notifications import NotificationService

router = APIRouter(prefix="/v1", tags=["operations"])
DbSession = Annotated[Session, Depends(get_db_session)]


class AcknowledgeResponse(BaseModel):
    acknowledged: int


@router.post("/execution-plans/prepare", response_model=ExecutionPlanView)
def prepare_constructed(
    request: PrepareConstructedRequest, session: DbSession
) -> ExecutionPlanView:
    return run_audited_mutation(
        session, lambda: MutationPlanService(session).prepare_constructed(request)
    )


@router.post("/execution-plans/commit", response_model=ExecutionPlanView)
def commit_plan(request: CommitPlanRequest, session: DbSession) -> ExecutionPlanView:
    return run_audited_mutation(
        session, lambda: MutationPlanService(session).commit(request)
    )


@router.post("/execution-plans/discard", response_model=ExecutionPlanView)
def discard_plan(request: DiscardPlanRequest, session: DbSession) -> ExecutionPlanView:
    return run_audited_mutation(
        session, lambda: MutationPlanService(session).discard(request)
    )


@router.get("/execution-plans/{plan_id}", response_model=ExecutionPlanView)
def get_plan(plan_id: uuid.UUID, session: DbSession) -> ExecutionPlanView:
    return MutationPlanService(session).get_plan(plan_id)


@router.post("/notifications/list", response_model=list[NotificationView])
def list_notifications(
    request: ListNotificationsRequest, session: DbSession
) -> list[NotificationView]:
    return NotificationService(session).list_for_actor(request)


@router.post("/notifications/acknowledge", response_model=AcknowledgeResponse)
def acknowledge_notifications(
    request: AcknowledgeNotificationsRequest, session: DbSession
) -> AcknowledgeResponse:
    count = run_audited_mutation(
        session, lambda: NotificationService(session).acknowledge(request)
    )
    return AcknowledgeResponse(acknowledged=count)
