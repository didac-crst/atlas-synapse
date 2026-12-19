"""Persistence for the TimeEvents functional domain."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import and_, delete, func, or_, select, text
from sqlalchemy.orm import Session

from semantic_memory.models.time_events import TimeEvent, TimeEventEntity
from semantic_memory.services.time_events.bounds import OccurrenceBounds


class TimeEventRepository:
    def __init__(self, session: Session) -> None:
        self._session = session

    def get(self, time_event_id: uuid.UUID) -> TimeEvent | None:
        return self._session.get(TimeEvent, time_event_id)

    def list_entity_ids(self, time_event_id: uuid.UUID) -> list[uuid.UUID]:
        rows = self._session.scalars(
            select(TimeEventEntity.entity_id).where(
                TimeEventEntity.time_event_id == time_event_id
            )
        )
        return list(rows)

    def count_for_entity(self, entity_id: uuid.UUID) -> int:
        return int(
            self._session.scalar(
                select(func.count())
                .select_from(TimeEventEntity)
                .where(TimeEventEntity.entity_id == entity_id)
            )
            or 0
        )

    def upsert(
        self,
        *,
        time_event_id: uuid.UUID,
        title: str,
        description: str | None,
        bounds: OccurrenceBounds,
        actor_id: uuid.UUID,
        source_id: uuid.UUID | None,
        entity_ids: list[uuid.UUID],
    ) -> TimeEvent:
        row = self.get(time_event_id)
        self._session.execute(
            text(
                "SET CONSTRAINTS time_event_min_association_ins, "
                "time_event_entity_min_association_del DEFERRED"
            )
        )
        if row is None:
            self._session.execute(
                text(
                    """
                    INSERT INTO time_event (
                      id, title, description, precision, start_at, end_at, occurrence,
                      created_by_actor_id, updated_by_actor_id, source_id
                    ) VALUES (
                      :id, :title, :description, :precision, :start_at, :end_at,
                      tstzrange(:start_at, :end_at, '[)'),
                      :actor_id, :actor_id, :source_id
                    )
                    """
                ),
                {
                    "id": time_event_id,
                    "title": title,
                    "description": description,
                    "precision": bounds.precision.value,
                    "start_at": bounds.start_at,
                    "end_at": bounds.end_at,
                    "actor_id": actor_id,
                    "source_id": source_id,
                },
            )
        else:
            from datetime import UTC, datetime as _dt

            row.title = title
            row.description = description
            row.precision = bounds.precision.value
            row.start_at = bounds.start_at
            row.end_at = bounds.end_at
            row.updated_by_actor_id = actor_id
            row.source_id = source_id
            row.updated_at = _dt.now(UTC)
            self._session.flush()
            self._session.execute(
                text(
                    "UPDATE time_event SET occurrence = tstzrange(:s, :e, '[)'), "
                    "updated_at = :u WHERE id = :id"
                ),
                {
                    "s": bounds.start_at,
                    "e": bounds.end_at,
                    "id": time_event_id,
                    "u": row.updated_at,
                },
            )

        # Keep min-association triggers deferred across replace so DELETE+INSERT
        # of the association set can complete before the check runs.
        self._session.execute(
            text(
                "SET CONSTRAINTS time_event_min_association_ins, "
                "time_event_entity_min_association_del DEFERRED"
            )
        )
        self._session.execute(
            delete(TimeEventEntity).where(TimeEventEntity.time_event_id == time_event_id)
        )
        for entity_id in entity_ids:
            self._session.add(
                TimeEventEntity(time_event_id=time_event_id, entity_id=entity_id)
            )
        self._session.flush()
        self._session.execute(
            text(
                "SET CONSTRAINTS time_event_min_association_ins, "
                "time_event_entity_min_association_del IMMEDIATE"
            )
        )
        row = self.get(time_event_id)
        assert row is not None
        return row

    def delete(self, time_event_id: uuid.UUID) -> None:
        row = self.get(time_event_id)
        if row is not None:
            self._session.delete(row)
            self._session.flush()

    def query(
        self,
        *,
        entity_id: uuid.UUID | None = None,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
        after_start_at: datetime | None = None,
        after_id: uuid.UUID | None = None,
    ) -> list[TimeEvent]:
        stmt = select(TimeEvent)
        if entity_id is not None:
            stmt = stmt.join(
                TimeEventEntity,
                TimeEventEntity.time_event_id == TimeEvent.id,
            ).where(TimeEventEntity.entity_id == entity_id)
        if window_start is not None and window_end is not None:
            stmt = stmt.where(
                text("occurrence && tstzrange(:ws, :we, '[)')").bindparams(
                    ws=window_start, we=window_end
                )
            )
        elif window_start is not None:
            stmt = stmt.where(TimeEvent.end_at > window_start)
        elif window_end is not None:
            stmt = stmt.where(TimeEvent.start_at < window_end)
        if after_start_at is not None and after_id is not None:
            stmt = stmt.where(
                or_(
                    TimeEvent.start_at > after_start_at,
                    and_(TimeEvent.start_at == after_start_at, TimeEvent.id > after_id),
                )
            )
            offset = 0
        stmt = (
            stmt.order_by(TimeEvent.start_at.asc(), TimeEvent.id.asc())
            .offset(offset)
            .limit(limit)
        )
        return list(self._session.scalars(stmt).unique())
