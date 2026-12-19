"""Shared statement validation for prepare/commit (parity with MutationRunner assert)."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy.orm import Session

from semantic_memory.exceptions import (
    CardinalityViolationError,
    DomainViolationError,
    InvalidLiteralTypeError,
    RangeViolationError,
    UnknownEntityError,
    ValidationFailedError,
)
from semantic_memory.models.enums import Cardinality, EntityStatus, ValueKind
from semantic_memory.repositories.entities import EntityRepository
from semantic_memory.repositories.ontology import OntologyRepository
from semantic_memory.repositories.statements import StatementRepository
from semantic_memory.services.conflicts import intervals_overlap
from semantic_memory.validation.literals import (
    normalize_object_identity,
    normalize_optional_to_utc,
    normalize_to_utc,
)


def normalize_plan_datetimes(payload: dict[str, Any]) -> dict[str, Any]:
    """Return a copy with UTC-normalized temporal fields."""
    out = dict(payload)
    try:
        if out.get("observed_at") is not None:
            out["observed_at"] = normalize_optional_to_utc(
                datetime.fromisoformat(str(out["observed_at"]))
            )
        if out.get("valid_from") is not None:
            out["valid_from"] = normalize_optional_to_utc(
                datetime.fromisoformat(str(out["valid_from"]))
            )
        if out.get("valid_to") is not None:
            out["valid_to"] = normalize_optional_to_utc(
                datetime.fromisoformat(str(out["valid_to"]))
            )
        if out.get("object_datetime") is not None:
            out["object_datetime"] = normalize_to_utc(
                datetime.fromisoformat(str(out["object_datetime"]))
            )
        if out.get("asserted_at") is not None:
            out["asserted_at"] = normalize_to_utc(
                datetime.fromisoformat(str(out["asserted_at"]))
            )
    except ValueError as exc:
        raise ValidationFailedError(str(exc), details={"field": "datetime"}) from exc
    return out


def validate_statement_payload(
    session: Session,
    payload: dict[str, Any],
) -> tuple[ValueKind, str, uuid.UUID]:
    """Validate value-kind, domain, and range. Returns (value_kind, predicate_key, revision_id)."""
    entities = EntityRepository(session)
    ontology = OntologyRepository(session)

    subject_entity_id = uuid.UUID(str(payload["subject_entity_id"]))
    predicate_id = uuid.UUID(str(payload["predicate_id"]))
    predicate_key = str(payload.get("predicate_key") or "")
    object_entity_id = (
        None
        if payload.get("object_entity_id") is None
        else uuid.UUID(str(payload["object_entity_id"]))
    )

    subject = entities.get(subject_entity_id)
    if subject is None or subject.status != EntityStatus.ACTIVE.value:
        raise UnknownEntityError(
            f"Subject entity {subject_entity_id} was not found or is inactive",
            details={"subject_entity_id": str(subject_entity_id)},
        )

    predicate = ontology.get_predicate(predicate_id)
    if predicate is None or predicate.current_revision_id is None:
        raise ValidationFailedError(
            "Predicate revision missing for commit",
            details={"predicate_id": str(predicate_id)},
        )
    revision = ontology.get_current_predicate_revision(predicate)
    if revision is None:
        raise ValidationFailedError(
            "Predicate has no current revision",
            details={"predicate_id": str(predicate_id)},
        )
    value_kind = ValueKind(revision.value_kind)

    object_fields = {
        ValueKind.ENTITY: object_entity_id,
        ValueKind.STRING: payload.get("object_string"),
        ValueKind.NUMBER: payload.get("object_number"),
        ValueKind.BOOLEAN: payload.get("object_boolean"),
        ValueKind.DATETIME: payload.get("object_datetime"),
        ValueKind.JSON: payload.get("object_json"),
    }
    if object_fields[value_kind] is None:
        raise InvalidLiteralTypeError(
            f"Predicate requires a {value_kind.value} object",
            details={"value_kind": value_kind.value, "predicate_key": predicate_key},
        )

    domain_ids = set(ontology.list_domain_class_ids(revision.id))
    if domain_ids:
        subject_types = [c.id for c, _ns in entities.list_types(subject_entity_id)]
        if not subject_types:
            raise DomainViolationError(
                "Subject entity has no ontology types for domain validation",
                details={"subject_entity_id": str(subject_entity_id)},
            )
        if not any(
            ontology.class_satisfies(class_id=class_id, allowed_class_ids=domain_ids)
            for class_id in subject_types
        ):
            raise DomainViolationError(
                "Subject entity type is outside the predicate domain",
                details={
                    "subject_entity_id": str(subject_entity_id),
                    "predicate_key": predicate_key,
                    "subject_class_ids": [str(item) for item in subject_types],
                    "domain_class_ids": [str(item) for item in domain_ids],
                },
            )

    if value_kind == ValueKind.ENTITY:
        assert object_entity_id is not None
        obj = entities.get(object_entity_id)
        if obj is None or obj.status != EntityStatus.ACTIVE.value:
            raise UnknownEntityError(
                f"Object entity {object_entity_id} was not found or is inactive",
                details={"object_entity_id": str(object_entity_id)},
            )
        range_ids = set(ontology.list_range_class_ids(revision.id))
        if range_ids:
            object_types = [c.id for c, _ns in entities.list_types(object_entity_id)]
            if not object_types:
                raise RangeViolationError(
                    "Object entity has no ontology types for range validation",
                    details={"object_entity_id": str(object_entity_id)},
                )
            if not any(
                ontology.class_satisfies(class_id=class_id, allowed_class_ids=range_ids)
                for class_id in object_types
            ):
                raise RangeViolationError(
                    "Object entity type is outside the predicate range",
                    details={
                        "object_entity_id": str(object_entity_id),
                        "predicate_key": predicate_key,
                        "object_class_ids": [str(item) for item in object_types],
                        "range_class_ids": [str(item) for item in range_ids],
                    },
                )

    # Ensure normalize succeeds with the same rules as MutationRunner.
    object_number = (
        None
        if payload.get("object_number") is None
        else Decimal(str(payload["object_number"]))
    )
    object_datetime = payload.get("object_datetime")
    if isinstance(object_datetime, str):
        object_datetime = datetime.fromisoformat(object_datetime)
    normalize_object_identity(
        value_kind=value_kind,
        object_entity_id=object_entity_id,
        object_string=payload.get("object_string"),
        object_number=object_number,
        object_boolean=payload.get("object_boolean"),
        object_datetime=object_datetime,
        object_json=payload.get("object_json"),
    )
    return value_kind, predicate_key or predicate.key, revision.id


def predicate_cardinality(session: Session, predicate_id: uuid.UUID) -> Cardinality:
    ontology = OntologyRepository(session)
    predicate = ontology.get_predicate(predicate_id)
    if predicate is None:
        raise ValidationFailedError(
            "Unknown predicate", details={"predicate_id": str(predicate_id)}
        )
    revision = ontology.get_current_predicate_revision(predicate)
    if revision is None:
        raise ValidationFailedError(
            "Predicate has no current revision",
            details={"predicate_id": str(predicate_id)},
        )
    return Cardinality(revision.cardinality)


def overlapping_cardinality_one_conflicts(
    session: Session,
    *,
    subject_entity_id: uuid.UUID,
    predicate_id: uuid.UUID,
    normalized_object: str,
    valid_from: datetime | None,
    valid_to: datetime | None,
    exclude_statement_ids: set[uuid.UUID] | None = None,
) -> list[uuid.UUID]:
    """Return existing asserted statement ids that would conflict under cardinality ONE.

    Prepare/commit must **block** these as invalid canonical assertions.
    Statements superseded/retracted in the **same plan** are excluded so a governed
    correction can validate the **final** intended state.
    """
    if predicate_cardinality(session, predicate_id) != Cardinality.ONE:
        return []
    excluded = exclude_statement_ids or set()
    statements = StatementRepository(session)
    others = statements.find_asserted_for_predicate(
        subject_entity_id=subject_entity_id,
        predicate_id=predicate_id,
    )
    conflicts: list[uuid.UUID] = []
    for other in others:
        if other.id in excluded:
            continue
        if other.normalized_object == normalized_object:
            # Same semantic object: reuse path, not a conflict.
            continue
        if not intervals_overlap(valid_from, valid_to, other.valid_from, other.valid_to):
            continue
        conflicts.append(other.id)
    return conflicts


def raise_if_cardinality_conflict(
    session: Session,
    *,
    subject_entity_id: uuid.UUID,
    predicate_id: uuid.UUID,
    predicate_key: str,
    normalized_object: str,
    valid_from: datetime | None,
    valid_to: datetime | None,
    exclude_statement_ids: set[uuid.UUID] | None = None,
) -> None:
    conflict_ids = overlapping_cardinality_one_conflicts(
        session,
        subject_entity_id=subject_entity_id,
        predicate_id=predicate_id,
        normalized_object=normalized_object,
        valid_from=valid_from,
        valid_to=valid_to,
        exclude_statement_ids=exclude_statement_ids,
    )
    if conflict_ids:
        raise CardinalityViolationError(
            "Cardinality-ONE assertion conflicts with existing asserted value(s); "
            "supersede/correct the prior statement or use an explicit governed "
            "conflict-evidence path — silent dual-assert is not allowed",
            details={
                "predicate_key": predicate_key,
                "subject_entity_id": str(subject_entity_id),
                "conflicting_statement_ids": [str(item) for item in conflict_ids],
            },
        )
