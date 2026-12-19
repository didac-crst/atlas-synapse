"""HTTP API for TimeEvents (Milestone K)."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.orm import Session

from semantic_memory.api.transactions import run_audited_mutation
from semantic_memory.db import get_db_session
from semantic_memory.schemas.time_events import (
    DeleteTimeEventRequest,
    GetTimeEventRequest,
    ListTimeEventsRequest,
    TimeEventView,
    UpsertTimeEventRequest,
)
from semantic_memory.services.time_events import TimeEventService

router = APIRouter(prefix="/v1/time-events", tags=["time-events"])
DbSession = Annotated[Session, Depends(get_db_session)]


class DeleteResponse(BaseModel):
    deleted: bool = True
    dry_run: bool = False
    operation_mode: str = "execute"
    would_persist: bool | None = None
    plan_id: str | None = None


@router.post("/upsert", response_model=TimeEventView)
def upsert_time_event(request: UpsertTimeEventRequest, session: DbSession) -> TimeEventView:
    return run_audited_mutation(session, lambda: TimeEventService(session).upsert(request))


@router.post("/delete", response_model=DeleteResponse)
def delete_time_event(request: DeleteTimeEventRequest, session: DbSession) -> DeleteResponse:
    result = run_audited_mutation(session, lambda: TimeEventService(session).delete(request))
    return DeleteResponse.model_validate(result)


@router.post("/list", response_model=list[TimeEventView])
def list_time_events(
    request: ListTimeEventsRequest, session: DbSession
) -> list[TimeEventView]:
    return TimeEventService(session).list(request)


@router.post("/get", response_model=TimeEventView)
def get_time_event(request: GetTimeEventRequest, session: DbSession) -> TimeEventView:
    return TimeEventService(session).get(request)
