"""AssumptionSet encode/verify for prepare/commit (ADR-012)."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime

from sqlalchemy.orm import Session

from semantic_memory.models import EntityStatus, OntologyClass, OntologyPredicate
from semantic_memory.models.enums import AssumptionKind
from semantic_memory.repositories.entities import EntityRepository
from semantic_memory.schemas.entities import ResolutionOutcome
from semantic_memory.schemas.execution_plans import PlanAssumption
from semantic_memory.services.identity import IdentityService
from semantic_memory.validation.normalization import normalize_text


def assumption_hash(assumptions: list[PlanAssumption]) -> str:
    payload = [a.model_dump(mode="json") for a in assumptions]
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def verify_assumptions(session: Session, assumptions: list[PlanAssumption]) -> str | None:
    """Return a stale reason string, or None if all assumptions still hold."""
    entities = EntityRepository(session)
    identity = IdentityService(session)

    for item in assumptions:
        details = item.details
        if item.kind == AssumptionKind.ENTITY_ACTIVE:
            entity_id = uuid.UUID(str(details["entity_id"]))
            row = entities.get(entity_id)
            if row is None or row.status != EntityStatus.ACTIVE.value:
                return f"entity_not_active:{entity_id}"
            survivor = entities.resolve_survivor_id(entity_id)
            if survivor != entity_id:
                return f"entity_merged:{entity_id}->{survivor}"

        elif item.kind == AssumptionKind.ENTITY_ABSENT_NAME_CLASS:
            class_id = uuid.UUID(str(details["class_id"]))
            name = str(details["canonical_name"])
            result = identity.resolve(
                canonical_name=name,
                class_id=class_id,
                adjudicate=False,
            )
            if result.outcome != ResolutionOutcome.CREATE:
                return (
                    f"entity_now_exists:{normalize_text(name)}:"
                    f"{details.get('class_key')}"
                )

        elif item.kind == AssumptionKind.ENTITY_ABSENT_EXTERNAL_REF:
            source_system = str(details["source_system"])
            external_id = str(details["external_id"])
            found = entities.find_by_external_reference(
                source_system=source_system, external_id=external_id
            )
            if found is not None:
                return f"external_ref_now_exists:{source_system}/{external_id}"

        elif item.kind == AssumptionKind.ONTOLOGY_CLASS:
            class_id = uuid.UUID(str(details["class_id"]))
            row = session.get(OntologyClass, class_id)
            if row is None or row.is_deprecated:
                return f"ontology_class_missing:{class_id}"
            expected_revision = details.get("revision_id")
            if expected_revision is not None:
                current = None if row.current_revision_id is None else str(row.current_revision_id)
                if current != str(expected_revision):
                    return f"ontology_class_revision_changed:{class_id}"

        elif item.kind == AssumptionKind.ONTOLOGY_PREDICATE:
            predicate_id = uuid.UUID(str(details["predicate_id"]))
            row = session.get(OntologyPredicate, predicate_id)
            if row is None or row.is_deprecated:
                return f"ontology_predicate_missing:{predicate_id}"
            expected_revision = details.get("revision_id")
            if expected_revision is not None:
                current = (
                    None if row.current_revision_id is None else str(row.current_revision_id)
                )
                if current != str(expected_revision):
                    return f"ontology_predicate_revision_changed:{predicate_id}"

        elif item.kind == AssumptionKind.TIME_EVENT_EXISTS:
            from semantic_memory.models.time_events import TimeEvent

            time_event_id = uuid.UUID(str(details["time_event_id"]))
            row = session.get(TimeEvent, time_event_id)
            if row is None:
                return f"time_event_missing:{time_event_id}"

        elif item.kind == AssumptionKind.TIME_EVENT_UNCHANGED:
            from semantic_memory.models.time_events import TimeEvent

            time_event_id = uuid.UUID(str(details["time_event_id"]))
            row = session.get(TimeEvent, time_event_id)
            if row is None:
                return f"time_event_missing:{time_event_id}"
            expected = details.get("updated_at")
            if expected is not None:
                current = row.updated_at.isoformat()
                # Compare instants, not string forms (offset vs Z).
                try:
                    expected_dt = datetime.fromisoformat(str(expected))
                    if row.updated_at != expected_dt and current != str(expected):
                        if abs((row.updated_at - expected_dt).total_seconds()) > 0:
                            return f"time_event_changed:{time_event_id}"
                except ValueError:
                    if current != str(expected):
                        return f"time_event_changed:{time_event_id}"

        else:
            return f"unknown_assumption_kind:{item.kind}"

    return None


def negative_name_class_assumption(
    *,
    canonical_name: str,
    class_key: str,
    class_id: uuid.UUID,
    namespace_key: str,
) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.ENTITY_ABSENT_NAME_CLASS,
        details={
            "canonical_name": canonical_name,
            "normalized_name": normalize_text(canonical_name),
            "class_key": class_key,
            "class_id": str(class_id),
            "namespace_key": namespace_key,
        },
    )


def entity_active_assumption(entity_id: uuid.UUID) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.ENTITY_ACTIVE,
        details={"entity_id": str(entity_id)},
    )


def ontology_class_assumption(
    class_id: uuid.UUID,
    class_key: str,
    *,
    revision_id: uuid.UUID | None = None,
) -> PlanAssumption:
    details: dict[str, str] = {"class_id": str(class_id), "class_key": class_key}
    if revision_id is not None:
        details["revision_id"] = str(revision_id)
    return PlanAssumption(kind=AssumptionKind.ONTOLOGY_CLASS, details=details)


def ontology_predicate_assumption(
    predicate_id: uuid.UUID,
    predicate_key: str,
    *,
    revision_id: uuid.UUID | None = None,
) -> PlanAssumption:
    details: dict[str, str] = {
        "predicate_id": str(predicate_id),
        "predicate_key": predicate_key,
    }
    if revision_id is not None:
        details["revision_id"] = str(revision_id)
    return PlanAssumption(kind=AssumptionKind.ONTOLOGY_PREDICATE, details=details)


def negative_external_ref_assumption(
    *, source_system: str, external_id: str
) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.ENTITY_ABSENT_EXTERNAL_REF,
        details={"source_system": source_system, "external_id": external_id},
    )


def time_event_exists_assumption(time_event_id: uuid.UUID) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.TIME_EVENT_EXISTS,
        details={"time_event_id": str(time_event_id)},
    )


def time_event_unchanged_assumption(
    time_event_id: uuid.UUID, *, updated_at: datetime
) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.TIME_EVENT_UNCHANGED,
        details={
            "time_event_id": str(time_event_id),
            "updated_at": updated_at.isoformat(),
        },
    )


def dedupe_assumptions(items: list[PlanAssumption]) -> list[PlanAssumption]:
    seen: set[str] = set()
    out: list[PlanAssumption] = []
    for item in items:
        key = json.dumps(item.model_dump(mode="json"), sort_keys=True, default=str)
        if key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out
