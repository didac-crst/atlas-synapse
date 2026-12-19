"""AssumptionSet encode/verify for prepare/commit (ADR-012)."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from semantic_memory.models import EntityStatus, OntologyClass, OntologyPredicate, Statement
from semantic_memory.models.enums import AssumptionKind, StatementStatus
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

        elif item.kind == AssumptionKind.STATEMENT_ASSERTED:
            statement_id = uuid.UUID(str(details["statement_id"]))
            row = session.get(Statement, statement_id)
            if row is None:
                return f"statement_missing:{statement_id}"
            if row.status != StatementStatus.ASSERTED.value:
                return f"statement_not_asserted:{statement_id}:{row.status}"

        elif item.kind == AssumptionKind.MEMORY_QUALITY_ISSUE_OPEN:
            from semantic_memory.models.enums import MemoryQualityIssueStatus
            from semantic_memory.models.memory_quality import MemoryQualityIssue

            issue_id = uuid.UUID(str(details["issue_id"]))
            issue = session.get(MemoryQualityIssue, issue_id)
            if issue is None:
                return f"memory_quality_issue_missing:{issue_id}"
            if issue.status != MemoryQualityIssueStatus.OPEN.value:
                return f"memory_quality_issue_not_open:{issue_id}:{issue.status}"

        elif item.kind == AssumptionKind.STATEMENT_SUPERSESSION_UNCHANGED:
            statement_id = uuid.UUID(str(details["statement_id"]))
            row = session.get(Statement, statement_id)
            if row is None:
                return f"statement_missing:{statement_id}"
            expected_status = str(details.get("status"))
            if row.status != expected_status:
                return f"statement_status_changed:{statement_id}:{row.status}"
            expected_succ = details.get("superseded_by_statement_id")
            current_succ = (
                None
                if row.superseded_by_statement_id is None
                else str(row.superseded_by_statement_id)
            )
            if current_succ != (None if expected_succ is None else str(expected_succ)):
                return f"supersession_edge_changed:{statement_id}"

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

        elif item.kind == AssumptionKind.LEARNING_SCOPE_UNCHANGED:
            from semantic_memory.models.learning import LearningScope

            scope_id = uuid.UUID(str(details["scope_id"]))
            row = session.get(LearningScope, scope_id)
            if row is None:
                return f"learning_scope_missing:{scope_id}"
            expected = details.get("updated_at")
            if expected is not None:
                try:
                    expected_dt = datetime.fromisoformat(str(expected))
                    if row.updated_at != expected_dt:
                        return f"learning_scope_changed:{scope_id}"
                except ValueError:
                    if row.updated_at.isoformat() != str(expected):
                        return f"learning_scope_changed:{scope_id}"

        elif item.kind == AssumptionKind.LEARNING_ITEM_UNCHANGED:
            from semantic_memory.models.learning import LearningItem

            item_id = uuid.UUID(str(details["learning_item_id"]))
            row = session.get(LearningItem, item_id)
            if row is None:
                return f"learning_item_missing:{item_id}"
            expected = details.get("updated_at")
            if expected is not None:
                try:
                    expected_dt = datetime.fromisoformat(str(expected))
                    if row.updated_at != expected_dt:
                        return f"learning_item_changed:{item_id}"
                except ValueError:
                    if row.updated_at.isoformat() != str(expected):
                        return f"learning_item_changed:{item_id}"

        elif item.kind == AssumptionKind.LEARNING_RESULT_UNSUPERSEDED:
            from semantic_memory.models.learning import LearningAssessmentResult

            result_id = uuid.UUID(str(details["result_id"]))
            row = session.get(LearningAssessmentResult, result_id)
            if row is None:
                return f"learning_result_missing:{result_id}"
            successor = session.scalar(
                select(LearningAssessmentResult).where(
                    LearningAssessmentResult.supersedes_result_id == result_id
                )
            )
            if successor is not None:
                return f"learning_result_already_superseded:{result_id}"

        elif item.kind == AssumptionKind.SOURCE_AUTHORITY_UNCHANGED:
            from semantic_memory.services.mutation_plan.source_authority import (
                authority_fingerprint,
                check_source_may_supersede,
            )

            statement_id = uuid.UUID(str(details["statement_id"]))
            source_id = uuid.UUID(str(details["source_id"]))
            row = session.get(Statement, statement_id)
            if row is None:
                return f"statement_missing:{statement_id}"
            expected = details.get("authority")
            current = authority_fingerprint(row)
            if expected != current:
                return f"source_authority_changed:{statement_id}"
            actor_raw = details.get("actor_id")
            actor_id = None if actor_raw is None else uuid.UUID(str(actor_raw))
            check = check_source_may_supersede(
                session, statement=row, source_id=source_id, actor_id=actor_id
            )
            if not check.ok:
                return f"source_authority_denied:{statement_id}:{check.error_code}"

        elif item.kind == AssumptionKind.SOURCE_PERMISSION_UNCHANGED:
            from semantic_memory.models.provenance import Source
            from semantic_memory.services.mutation_plan.source_authority import (
                actor_may_manage_source,
                source_permission_fingerprint,
            )

            source_id = uuid.UUID(str(details["source_id"]))
            actor_id = uuid.UUID(str(details["actor_id"]))
            source = session.get(Source, source_id)
            if source is None:
                return f"source_missing:{source_id}"
            expected = details.get("permission")
            if expected != source_permission_fingerprint(source):
                return f"source_permission_changed:{source_id}"
            check = actor_may_manage_source(
                session, actor_id=actor_id, source_id=source_id
            )
            if not check.ok:
                return f"source_permission_denied:{source_id}:{check.error_code}"

        elif item.kind == AssumptionKind.ACTOR_CAPABILITY:
            from semantic_memory.models.capabilities import Capability
            from semantic_memory.models.operations import Actor
            from semantic_memory.services.actors import ActorService

            actor_id = uuid.UUID(str(details["actor_id"]))
            capability = str(details["capability"])
            actor = session.get(Actor, actor_id)
            if actor is None:
                return f"authorization_revoked:actor_missing:{actor_id}"
            try:
                ActorService(session).require_active_actor(actor.name)
                ActorService(session).require_capability(actor, capability)
            except Exception as exc:  # noqa: BLE001
                code = getattr(exc, "error_code", "UNAUTHORIZED_OPERATION")
                return f"authorization_revoked:{code}:{capability}"
            _ = Capability

        elif item.kind == AssumptionKind.LEARNER_ACCESS:
            from semantic_memory.models.capabilities import Capability
            from semantic_memory.models.operations import Actor

            actor_id = uuid.UUID(str(details["actor_id"]))
            learner_id = uuid.UUID(str(details["learner_entity_id"]))
            actor = session.get(Actor, actor_id)
            if actor is None:
                return f"authorization_revoked:actor_missing:{actor_id}"
            caps = {str(item) for item in actor.capabilities}
            if Capability.ADMIN.value not in caps and actor.name != f"learner:{learner_id}":
                return f"authorization_revoked:learner_access:{learner_id}"

        elif item.kind == AssumptionKind.MERGE_STATEMENT_SET:
            source_id = uuid.UUID(str(details["source_entity_id"]))
            expected = sorted(str(item) for item in (details.get("statement_ids") or []))
            current_rows = list(
                session.scalars(
                    select(Statement.id).where(
                        (Statement.subject_entity_id == source_id)
                        | (Statement.object_entity_id == source_id)
                    )
                ).all()
            )
            current = sorted(str(item) for item in current_rows)
            if current != expected:
                return f"merge_statement_set_changed:{source_id}"

        elif item.kind == AssumptionKind.ONTOLOGY_PROPOSAL_APPLYABLE:
            from semantic_memory.models.enums import ProposalStatus
            from semantic_memory.models.governance import OntologyProposal

            proposal_id = uuid.UUID(str(details["proposal_id"]))
            row = session.get(OntologyProposal, proposal_id)
            if row is None:
                return f"ontology_proposal_missing:{proposal_id}"
            if details.get("already_applied"):
                if row.status != ProposalStatus.ACCEPTED.value:
                    return f"ontology_proposal_not_accepted:{proposal_id}:{row.status}"
            elif row.status not in {
                ProposalStatus.SUBMITTED.value,
                ProposalStatus.IN_REVIEW.value,
            }:
                return f"ontology_proposal_not_applyable:{proposal_id}:{row.status}"
            expected = details.get("updated_at")
            if expected is not None:
                try:
                    expected_dt = datetime.fromisoformat(str(expected))
                    if row.updated_at != expected_dt:
                        return f"ontology_proposal_changed:{proposal_id}"
                except ValueError:
                    if row.updated_at.isoformat() != str(expected):
                        return f"ontology_proposal_changed:{proposal_id}"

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


def statement_asserted_assumption(statement_id: uuid.UUID) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.STATEMENT_ASSERTED,
        details={"statement_id": str(statement_id)},
    )


def memory_quality_issue_open_assumption(issue_id: uuid.UUID) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.MEMORY_QUALITY_ISSUE_OPEN,
        details={"issue_id": str(issue_id)},
    )


def statement_supersession_unchanged_assumption(
    *,
    statement_id: uuid.UUID,
    status: str,
    superseded_by_statement_id: uuid.UUID | None,
) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.STATEMENT_SUPERSESSION_UNCHANGED,
        details={
            "statement_id": str(statement_id),
            "status": status,
            "superseded_by_statement_id": None
            if superseded_by_statement_id is None
            else str(superseded_by_statement_id),
        },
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


def ontology_proposal_applyable_assumption(
    *,
    proposal_id: uuid.UUID,
    status: str,
    updated_at: datetime,
    already_applied: bool = False,
) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.ONTOLOGY_PROPOSAL_APPLYABLE,
        details={
            "proposal_id": str(proposal_id),
            "status": status,
            "updated_at": updated_at.isoformat(),
            "already_applied": already_applied,
        },
    )


def source_authority_unchanged_assumption(
    *,
    statement_id: uuid.UUID,
    source_id: uuid.UUID,
    authority: dict,
    actor_id: uuid.UUID | None = None,
) -> PlanAssumption:
    details: dict = {
        "statement_id": str(statement_id),
        "source_id": str(source_id),
        "authority": authority,
    }
    if actor_id is not None:
        details["actor_id"] = str(actor_id)
    return PlanAssumption(
        kind=AssumptionKind.SOURCE_AUTHORITY_UNCHANGED,
        details=details,
    )


def source_permission_unchanged_assumption(
    *,
    source_id: uuid.UUID,
    actor_id: uuid.UUID,
    permission: dict,
) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.SOURCE_PERMISSION_UNCHANGED,
        details={
            "source_id": str(source_id),
            "actor_id": str(actor_id),
            "permission": permission,
        },
    )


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


def learning_scope_unchanged_assumption(
    scope_id: uuid.UUID, *, updated_at: datetime
) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.LEARNING_SCOPE_UNCHANGED,
        details={"scope_id": str(scope_id), "updated_at": updated_at.isoformat()},
    )


def learning_item_unchanged_assumption(
    learning_item_id: uuid.UUID, *, updated_at: datetime
) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.LEARNING_ITEM_UNCHANGED,
        details={
            "learning_item_id": str(learning_item_id),
            "updated_at": updated_at.isoformat(),
        },
    )


def learning_result_unsuperseded_assumption(result_id: uuid.UUID) -> PlanAssumption:
    return PlanAssumption(
        kind=AssumptionKind.LEARNING_RESULT_UNSUPERSEDED,
        details={"result_id": str(result_id)},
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
