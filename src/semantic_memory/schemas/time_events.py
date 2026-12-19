"""TimeEvents request/response schemas (Milestone K)."""

from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, Field, model_validator

from semantic_memory.models.enums import TimeEventPrecision
from semantic_memory.schemas.common import DryRunResponseFields, MutationEnvelope


class TimeEventView(DryRunResponseFields):
    time_event_id: uuid.UUID
    title: str
    description: str | None = None
    precision: TimeEventPrecision
    start_at: datetime
    end_at: datetime
    entity_ids: list[uuid.UUID] = Field(default_factory=list)
    source_id: uuid.UUID | None = None
    created_by_actor_id: uuid.UUID
    updated_by_actor_id: uuid.UUID
    created_at: datetime
    updated_at: datetime
    plan_id: uuid.UUID | None = None


class UpsertTimeEventRequest(MutationEnvelope):
    """Create or replace a TimeEvent and its final association set."""

    time_event_id: uuid.UUID | None = None
    title: str = Field(min_length=1)
    description: str | None = None
    precision: TimeEventPrecision
    start_at: datetime | None = None
    end_at: datetime | None = None
    year: int | None = None
    month: int | None = None
    day: int | None = None
    timezone: str | None = Field(
        default=None,
        description=(
            "IANA timezone for year/month/day civil bounds. Omitted values use "
            "the UTC civil calendar. Datetime precision already stores absolute "
            "instants and must not set timezone."
        ),
    )
    entity_ids: list[uuid.UUID] = Field(default_factory=list)
    entity_client_item_ids: list[str] = Field(default_factory=list)
    source_id: uuid.UUID | None = None
    expected_updated_at: datetime | None = Field(
        default=None,
        description="Optimistic concurrency token for updates (STALE if changed).",
    )

    @model_validator(mode="after")
    def _associations(self) -> UpsertTimeEventRequest:
        refs = list(self.entity_ids) + list(self.entity_client_item_ids)
        if not refs:
            raise ValueError(
                "TimeEvent requires at least one entity association "
                "(entity_ids and/or entity_client_item_ids)"
            )
        if len(self.entity_client_item_ids) != len(set(self.entity_client_item_ids)):
            raise ValueError("entity_client_item_ids must be unique")
        if len(self.entity_ids) != len(set(self.entity_ids)):
            raise ValueError("entity_ids must be unique")
        return self


class DeleteTimeEventRequest(MutationEnvelope):
    time_event_id: uuid.UUID
    expected_updated_at: datetime | None = None


class ListTimeEventsRequest(BaseModel):
    actor_key: str = Field(min_length=1)
    entity_id: uuid.UUID | None = None
    window_start: datetime | None = None
    window_end: datetime | None = None
    limit: int = Field(default=50, ge=1, le=500)
    offset: int = Field(
        default=0,
        ge=0,
        description=(
            "Offset over start_at ASC, id ASC. Deterministic on an unchanged "
            "dataset. Concurrent inserts or deletes can skip or repeat rows."
        ),
    )
    after_start_at: datetime | None = Field(
        default=None,
        description="Cursor: exclusive start_at of the last event from the previous page.",
    )
    after_id: uuid.UUID | None = Field(
        default=None,
        description="Cursor: exclusive id tie-break of the last event from the previous page.",
    )

    @model_validator(mode="after")
    def _pagination(self) -> ListTimeEventsRequest:
        cursor = self.after_start_at is not None or self.after_id is not None
        if (self.after_start_at is None) != (self.after_id is None):
            raise ValueError("after_start_at and after_id must be supplied together")
        if cursor and self.offset:
            raise ValueError("offset cannot be combined with a cursor")
        return self


class GetTimeEventRequest(BaseModel):
    actor_key: str = Field(min_length=1)
    time_event_id: uuid.UUID
