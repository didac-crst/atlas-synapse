"""Milestone K: TimeEvents N:N functional domain acceptance tests."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from semantic_memory.exceptions import ValidationFailedError
from semantic_memory.models import ActorType, Entity
from semantic_memory.models.enums import (
    CommitPolicy,
    ExecutionPlanStatus,
    TimeEventPrecision,
)
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.execution_plans import (
    PlanEntityIntent,
    PlanTimeEventIntent,
    PrepareConstructedRequest,
)
from semantic_memory.schemas.time_events import (
    DeleteTimeEventRequest,
    GetTimeEventRequest,
    ListTimeEventsRequest,
    UpsertTimeEventRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.services.time_events import TimeEventService
from semantic_memory.services.time_events.bounds import normalize_occurrence


def _ensure_actor(session: Session, key: str = "writer") -> None:
    ActorService(session).ensure(ActorEnsureRequest(key=key, actor_type=ActorType.AGENT))


def _create_doc(session: Session, name: str | None = None) -> uuid.UUID:
    _ensure_actor(session)
    service = MutationPlanService(session)
    view = service.prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="e1",
                    canonical_name=name or f"TE Doc {uuid.uuid4().hex[:8]}",
                    class_key="Document",
                )
            ],
        )
    )
    assert view.status == ExecutionPlanStatus.COMMITTED
    return view.client_id_map["e1"]


def test_normalize_day_and_year_bounds() -> None:
    day = normalize_occurrence(precision=TimeEventPrecision.DAY, year=2024, month=3, day=15)
    assert day.start_at == datetime(2024, 3, 15, tzinfo=UTC)
    assert day.end_at == datetime(2024, 3, 16, tzinfo=UTC)
    year = normalize_occurrence(precision=TimeEventPrecision.YEAR, year=2024)
    assert year.end_at == datetime(2025, 1, 1, tzinfo=UTC)


def test_upsert_requires_association() -> None:
    with pytest.raises(Exception, match="at least one entity"):
        UpsertTimeEventRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            title="Orphan",
            precision=TimeEventPrecision.DAY,
            year=2024,
            month=1,
            day=1,
            entity_ids=[],
        )


def test_create_with_multiple_entities_and_queries(db_session: Session) -> None:
    a = _create_doc(db_session, "Palanoria TE")
    b = _create_doc(db_session, "Airbus TE")
    svc = TimeEventService(db_session)
    created = svc.upsert(
        UpsertTimeEventRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            title="Kickoff",
            description="Occurrence note only on TimeEvent",
            precision=TimeEventPrecision.DAY,
            year=2024,
            month=6,
            day=10,
            entity_ids=[a, b],
        )
    )
    assert created.title == "Kickoff"
    assert set(created.entity_ids) == {a, b}

    by_entity = svc.list(
        ListTimeEventsRequest(actor_key="writer", entity_id=a, limit=20)
    )
    assert any(item.time_event_id == created.time_event_id for item in by_entity)

    window = svc.list(
        ListTimeEventsRequest(
            actor_key="writer",
            entity_id=b,
            window_start=datetime(2024, 6, 1, tzinfo=UTC),
            window_end=datetime(2024, 7, 1, tzinfo=UTC),
            limit=20,
        )
    )
    assert any(item.time_event_id == created.time_event_id for item in window)

    miss = svc.list(
        ListTimeEventsRequest(
            actor_key="writer",
            entity_id=b,
            window_start=datetime(2025, 1, 1, tzinfo=UTC),
            window_end=datetime(2025, 2, 1, tzinfo=UTC),
            limit=20,
        )
    )
    assert all(item.time_event_id != created.time_event_id for item in miss)


def test_atomic_create_entity_and_time_event(db_session: Session) -> None:
    _ensure_actor(db_session)
    view = MutationPlanService(db_session).prepare_constructed(
        PrepareConstructedRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            commit_policy=CommitPolicy.AUTO,
            entities=[
                PlanEntityIntent(
                    client_item_id="org",
                    canonical_name=f"New Org {uuid.uuid4().hex[:8]}",
                    class_key="Organization",
                )
            ],
            time_events=[
                PlanTimeEventIntent(
                    client_item_id="te",
                    title="Founded",
                    precision=TimeEventPrecision.YEAR,
                    year=2020,
                    entity_client_item_ids=["org"],
                )
            ],
        )
    )
    assert view.status == ExecutionPlanStatus.COMMITTED
    assert "org" in view.client_id_map
    assert "te" in view.client_id_map
    te = TimeEventService(db_session).get(
        GetTimeEventRequest(actor_key="writer", time_event_id=view.client_id_map["te"])
    )
    assert te.entity_ids == [view.client_id_map["org"]]


def test_reject_remove_last_association(db_session: Session) -> None:
    entity = _create_doc(db_session)
    svc = TimeEventService(db_session)
    created = svc.upsert(
        UpsertTimeEventRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            title="Solo",
            precision=TimeEventPrecision.MONTH,
            year=2024,
            month=5,
            entity_ids=[entity],
        )
    )
    with pytest.raises(Exception, match="at least one entity"):
        UpsertTimeEventRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            time_event_id=created.time_event_id,
            title="Solo",
            precision=TimeEventPrecision.MONTH,
            year=2024,
            month=5,
            entity_ids=[],
        )


def test_reassign_associations(db_session: Session) -> None:
    a = _create_doc(db_session, "A")
    b = _create_doc(db_session, "B")
    svc = TimeEventService(db_session)
    created = svc.upsert(
        UpsertTimeEventRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            title="Move",
            precision=TimeEventPrecision.DAY,
            year=2024,
            month=1,
            day=2,
            entity_ids=[a],
        )
    )
    updated = svc.upsert(
        UpsertTimeEventRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            time_event_id=created.time_event_id,
            title="Move",
            precision=TimeEventPrecision.DAY,
            year=2024,
            month=1,
            day=2,
            entity_ids=[b],
            expected_updated_at=created.updated_at,
        )
    )
    assert updated.entity_ids == [b]


def test_delete_cascades_associations_only(db_session: Session) -> None:
    entity = _create_doc(db_session)
    svc = TimeEventService(db_session)
    created = svc.upsert(
        UpsertTimeEventRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            title="Temp",
            precision=TimeEventPrecision.DAY,
            year=2023,
            month=1,
            day=1,
            entity_ids=[entity],
        )
    )
    svc.delete(
        DeleteTimeEventRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            time_event_id=created.time_event_id,
        )
    )
    assert db_session.get(Entity, entity) is not None
    with pytest.raises(ValidationFailedError, match="Unknown TimeEvent"):
        svc.get(
            GetTimeEventRequest(actor_key="writer", time_event_id=created.time_event_id)
        )


def test_entity_merge_restricted_while_associated(db_session: Session) -> None:
    from semantic_memory.schemas.conflicts import MergeEntityRequest
    from semantic_memory.services.entities import EntityService

    source = _create_doc(db_session, "Source TE")
    target = _create_doc(db_session, "Target TE")
    TimeEventService(db_session).upsert(
        UpsertTimeEventRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            title="Linked",
            precision=TimeEventPrecision.YEAR,
            year=2021,
            entity_ids=[source],
        )
    )
    with pytest.raises(ValidationFailedError, match="TimeEvent associations"):
        EntityService(db_session).merge_entity(
            MergeEntityRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                source_entity_id=source,
                target_entity_id=target,
            )
        )


def test_stale_update_on_concurrency_token(db_session: Session) -> None:
    entity = _create_doc(db_session)
    svc = TimeEventService(db_session)
    created = svc.upsert(
        UpsertTimeEventRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            title="V1",
            precision=TimeEventPrecision.DAY,
            year=2024,
            month=8,
            day=1,
            entity_ids=[entity],
        )
    )
    svc.upsert(
        UpsertTimeEventRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            time_event_id=created.time_event_id,
            title="V2",
            precision=TimeEventPrecision.DAY,
            year=2024,
            month=8,
            day=1,
            entity_ids=[entity],
            expected_updated_at=created.updated_at,
        )
    )
    with pytest.raises(ValidationFailedError):
        svc.upsert(
            UpsertTimeEventRequest(
                actor_key="writer",
                request_id=uuid.uuid4(),
                idempotency_key=str(uuid.uuid4()),
                time_event_id=created.time_event_id,
                title="V3",
                precision=TimeEventPrecision.DAY,
                year=2024,
                month=8,
                day=1,
                entity_ids=[entity],
                expected_updated_at=created.updated_at,  # stale token
            )
        )


def test_occurrence_gist_index_used(db_session: Session) -> None:
    entity = _create_doc(db_session)
    TimeEventService(db_session).upsert(
        UpsertTimeEventRequest(
            actor_key="writer",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            title="Indexed",
            precision=TimeEventPrecision.DAY,
            year=2024,
            month=9,
            day=9,
            entity_ids=[entity],
        )
    )
    plan = db_session.execute(
        text(
            """
            EXPLAIN (FORMAT TEXT)
            SELECT id FROM time_event
            WHERE occurrence && tstzrange('2024-09-01+00', '2024-10-01+00', '[)')
            """
        )
    ).fetchall()
    joined = "\n".join(str(row[0]) for row in plan)
    assert "ix_time_event_occurrence" in joined or "Index Scan" in joined
