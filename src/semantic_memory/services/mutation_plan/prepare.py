"""Prepare constructed intents into immutable READY plans."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from semantic_memory.exceptions import UnknownClassError, UnknownPredicateError
from semantic_memory.models.enums import ExecutionPlanStatus, PlanOpType
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.repositories.entities import EntityRepository
from semantic_memory.repositories.ontology import OntologyRepository
from semantic_memory.schemas.entities import ResolutionOutcome
from semantic_memory.repositories.time_events import TimeEventRepository
from semantic_memory.schemas.execution_plans import (
    PlanAssumption,
    PlanBlocker,
    PlanEntityIntent,
    PlanOp,
    PlanStatementIntent,
    PlanTimeEventIntent,
    PrepareConstructedRequest,
)
from semantic_memory.services.identity import IdentityService
from semantic_memory.services.mutation_plan.assumptions import (
    assumption_hash,
    dedupe_assumptions,
    entity_active_assumption,
    negative_external_ref_assumption,
    negative_name_class_assumption,
    ontology_class_assumption,
    ontology_predicate_assumption,
    time_event_exists_assumption,
    time_event_unchanged_assumption,
)
from semantic_memory.services.time_events.bounds import normalize_occurrence


class PrepareEngine:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._entities = EntityRepository(session)
        self._ontology = OntologyRepository(session)
        self._identity = IdentityService(session)
        self._time_events = TimeEventRepository(session)

    def prepare_constructed(
        self,
        request: PrepareConstructedRequest,
        *,
        actor_id: uuid.UUID,
        plan: ExecutionPlan | None = None,
    ) -> ExecutionPlan:
        ops: list[PlanOp] = []
        assumptions: list[PlanAssumption] = []
        blockers: list[PlanBlocker] = []
        client_id_map: dict[str, uuid.UUID] = {}

        for entity_item in request.entities:
            self._prepare_entity(
                entity_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
            )

        for statement_item in request.statements:
            self._prepare_statement(
                statement_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
            )

        for time_event_item in request.time_events:
            self._prepare_time_event(
                time_event_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
            )

        assumptions = dedupe_assumptions(assumptions)
        status = (
            ExecutionPlanStatus.BLOCKED.value
            if blockers
            else ExecutionPlanStatus.READY.value
        )
        payload = {
            "status": status,
            "ops_json": [op.model_dump(mode="json") for op in ops],
            "assumptions_json": [a.model_dump(mode="json") for a in assumptions],
            "assumption_hash": None if blockers else assumption_hash(assumptions),
            "client_id_map_json": {k: str(v) for k, v in client_id_map.items()},
            "blockers_json": [b.model_dump(mode="json") for b in blockers],
            "intent_json": request.model_dump(mode="json"),
            "execution_mode": request.execution_mode.value,
            "commit_policy": request.commit_policy.value,
        }

        if plan is None:
            plan = ExecutionPlan(
                actor_id=actor_id,
                request_id=request.request_id,
                idempotency_key=request.idempotency_key,
                **payload,
            )
            self._session.add(plan)
        else:
            for key, value in payload.items():
                setattr(plan, key, value)
        self._session.flush()
        return plan

    def _prepare_entity(
        self,
        item: PlanEntityIntent,
        *,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        client_id_map: dict[str, uuid.UUID],
    ) -> None:
        ontology_class = self._ontology.get_class_by_key(
            namespace_key=item.namespace_key, class_key=item.class_key
        )
        if ontology_class is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code=UnknownClassError.error_code,
                    message=f"Unknown class: {item.class_key}",
                    details={
                        "class_key": item.class_key,
                        "namespace_key": item.namespace_key,
                    },
                )
            )
            return

        assumptions.append(
            ontology_class_assumption(
                ontology_class.id,
                item.class_key,
                revision_id=ontology_class.current_revision_id,
            )
        )

        ext = item.external_reference
        if ext is not None:
            existing = self._entities.find_by_external_reference(
                source_system=ext.source_system, external_id=ext.external_id
            )
            if existing is not None:
                client_id_map[item.client_item_id] = existing.id
                assumptions.append(entity_active_assumption(existing.id))
                return
            assumptions.append(
                negative_external_ref_assumption(
                    source_system=ext.source_system, external_id=ext.external_id
                )
            )

        resolution = self._identity.resolve(
            canonical_name=item.canonical_name,
            class_id=ontology_class.id,
            external_source_system=None if ext is None else ext.source_system,
            external_id=None if ext is None else ext.external_id,
            adjudicate=False,
        )
        if resolution.outcome == ResolutionOutcome.AMBIGUOUS:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="AMBIGUOUS_ENTITY",
                    message="Entity identity is ambiguous; clarification required",
                    details={
                        "canonical_name": item.canonical_name,
                        "class_key": item.class_key,
                    },
                )
            )
            return
        if resolution.outcome == ResolutionOutcome.REUSE and resolution.entity is not None:
            client_id_map[item.client_item_id] = resolution.entity.id
            assumptions.append(entity_active_assumption(resolution.entity.id))
            return

        entity_id = uuid.uuid4()
        client_id_map[item.client_item_id] = entity_id
        assumptions.append(
            negative_name_class_assumption(
                canonical_name=item.canonical_name,
                class_key=item.class_key,
                class_id=ontology_class.id,
                namespace_key=item.namespace_key,
            )
        )
        ops.append(
            PlanOp(
                op_type=PlanOpType.CREATE_ENTITY,
                client_item_id=item.client_item_id,
                payload={
                    "entity_id": str(entity_id),
                    "canonical_name": item.canonical_name,
                    "class_id": str(ontology_class.id),
                    "class_key": item.class_key,
                    "namespace_key": item.namespace_key,
                    "aliases": list(item.aliases),
                    "external_reference": None
                    if ext is None
                    else ext.model_dump(mode="json"),
                },
            )
        )

    def _prepare_statement(
        self,
        item: PlanStatementIntent,
        *,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        client_id_map: dict[str, uuid.UUID],
    ) -> None:
        predicate = self._ontology.get_predicate_by_key(
            namespace_key=item.namespace_key, predicate_key=item.predicate_key
        )
        if predicate is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code=UnknownPredicateError.error_code,
                    message=f"Unknown predicate: {item.predicate_key}",
                    details={
                        "predicate_key": item.predicate_key,
                        "namespace_key": item.namespace_key,
                    },
                )
            )
            return
        assumptions.append(
            ontology_predicate_assumption(
                predicate.id,
                item.predicate_key,
                revision_id=predicate.current_revision_id,
            )
        )

        try:
            subject_id = self._resolve_ref(
                entity_id=item.subject_entity_id,
                client_item_id=item.subject_client_item_id,
                client_id_map=client_id_map,
                field_name="subject",
            )
            object_entity_id = item.object_entity_id
            if item.object_client_item_id is not None:
                object_entity_id = self._resolve_ref(
                    entity_id=None,
                    client_item_id=item.object_client_item_id,
                    client_id_map=client_id_map,
                    field_name="object",
                )
        except KeyError as exc:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="UNRESOLVED_CLIENT_REF",
                    message=str(exc),
                    details={},
                )
            )
            return

        if item.subject_entity_id is not None:
            assumptions.append(entity_active_assumption(subject_id))
        if object_entity_id is not None and item.object_entity_id is not None:
            assumptions.append(entity_active_assumption(object_entity_id))

        statement_id = uuid.uuid4()
        payload: dict[str, Any] = {
            "statement_id": str(statement_id),
            "subject_entity_id": str(subject_id),
            "predicate_id": str(predicate.id),
            "predicate_key": item.predicate_key,
            "namespace_key": item.namespace_key,
            "object_entity_id": None if object_entity_id is None else str(object_entity_id),
            "object_string": item.object_string,
            "object_number": None
            if item.object_number is None
            else str(item.object_number),
            "object_boolean": item.object_boolean,
            "object_datetime": None
            if item.object_datetime is None
            else item.object_datetime.isoformat(),
            "observed_at": None
            if item.observed_at is None
            else item.observed_at.isoformat(),
            "valid_from": None if item.valid_from is None else item.valid_from.isoformat(),
            "valid_to": None if item.valid_to is None else item.valid_to.isoformat(),
            "asserted_at": datetime.now(UTC).isoformat(),
        }
        client_id_map[item.client_item_id] = statement_id
        ops.append(
            PlanOp(
                op_type=PlanOpType.ASSERT_STATEMENT,
                client_item_id=item.client_item_id,
                payload=payload,
            )
        )

    def _prepare_time_event(
        self,
        item: PlanTimeEventIntent,
        *,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        client_id_map: dict[str, uuid.UUID],
    ) -> None:
        if item.delete:
            assert item.time_event_id is not None
            existing = self._time_events.get(item.time_event_id)
            if existing is None:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code="UNKNOWN_TIME_EVENT",
                        message="Unknown TimeEvent",
                        details={"time_event_id": str(item.time_event_id)},
                    )
                )
                return
            assumptions.append(time_event_exists_assumption(item.time_event_id))
            if item.expected_updated_at is not None:
                assumptions.append(
                    time_event_unchanged_assumption(
                        item.time_event_id, updated_at=item.expected_updated_at
                    )
                )
            client_id_map[item.client_item_id] = item.time_event_id
            ops.append(
                PlanOp(
                    op_type=PlanOpType.DELETE_TIME_EVENT,
                    client_item_id=item.client_item_id,
                    payload={"time_event_id": str(item.time_event_id)},
                )
            )
            return

        resolved_entity_ids: list[uuid.UUID] = []
        for entity_id in item.entity_ids:
            row = self._entities.get(entity_id)
            if row is None:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code="UNKNOWN_ENTITY",
                        message="Associated entity not found",
                        details={"entity_id": str(entity_id)},
                    )
                )
                continue
            assumptions.append(entity_active_assumption(entity_id))
            resolved_entity_ids.append(entity_id)
        for client_item_id in item.entity_client_item_ids:
            if client_item_id not in client_id_map:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code="UNKNOWN_ENTITY_REF",
                        message=(
                            "entity_client_item_id not allocated in this plan "
                            f"({client_item_id})"
                        ),
                        details={"entity_client_item_id": client_item_id},
                    )
                )
                continue
            resolved_entity_ids.append(client_id_map[client_item_id])

        # Deduplicate while preserving order
        seen: set[uuid.UUID] = set()
        unique_ids: list[uuid.UUID] = []
        for entity_id in resolved_entity_ids:
            if entity_id in seen:
                continue
            seen.add(entity_id)
            unique_ids.append(entity_id)

        if not unique_ids and not blockers:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="TIME_EVENT_NO_ENTITIES",
                    message="TimeEvent requires at least one entity association",
                    details={},
                )
            )
            return
        if blockers:
            return

        try:
            bounds = normalize_occurrence(
                precision=item.precision,  # type: ignore[arg-type]
                start_at=item.start_at,
                end_at=item.end_at,
                year=item.year,
                month=item.month,
                day=item.day,
            )
        except Exception as exc:  # noqa: BLE001 — ValidationFailedError or ValueError
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="INVALID_TIME_EVENT_BOUNDS",
                    message=str(getattr(exc, "message", None) or exc),
                    details=getattr(exc, "details", {}) or {},
                )
            )
            return

        if item.time_event_id is not None:
            existing = self._time_events.get(item.time_event_id)
            if existing is None:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code="UNKNOWN_TIME_EVENT",
                        message="Unknown TimeEvent",
                        details={"time_event_id": str(item.time_event_id)},
                    )
                )
                return
            assumptions.append(time_event_exists_assumption(item.time_event_id))
            token = item.expected_updated_at or existing.updated_at
            assumptions.append(
                time_event_unchanged_assumption(item.time_event_id, updated_at=token)
            )
            time_event_id = item.time_event_id
        else:
            time_event_id = uuid.uuid4()

        client_id_map[item.client_item_id] = time_event_id
        ops.append(
            PlanOp(
                op_type=PlanOpType.UPSERT_TIME_EVENT,
                client_item_id=item.client_item_id,
                payload={
                    "time_event_id": str(time_event_id),
                    "title": item.title,
                    "description": item.description,
                    "precision": bounds.precision.value,
                    "start_at": bounds.start_at.isoformat(),
                    "end_at": bounds.end_at.isoformat(),
                    "entity_ids": [str(eid) for eid in unique_ids],
                    "source_id": None if item.source_id is None else str(item.source_id),
                },
            )
        )

    def _resolve_ref(
        self,
        *,
        entity_id: uuid.UUID | None,
        client_item_id: str | None,
        client_id_map: dict[str, uuid.UUID],
        field_name: str,
    ) -> uuid.UUID:
        if entity_id is not None:
            return entity_id
        if client_item_id is None:
            raise KeyError(f"Missing {field_name} reference")
        if client_item_id not in client_id_map:
            raise KeyError(f"Unknown {field_name} client_item_id: {client_item_id}")
        return client_id_map[client_item_id]
