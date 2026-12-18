"""Decision-free commit applicator for READY execution plans."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from semantic_memory.exceptions import DomainError, ValidationFailedError
from semantic_memory.models import OntologyPredicateRevision
from semantic_memory.models.enums import (
    AliasIdentityStrength,
    ExecutionPlanStatus,
    PlanOpType,
    ValueKind,
)
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.repositories.entities import EntityRepository
from semantic_memory.repositories.ontology import OntologyRepository
from semantic_memory.repositories.statements import StatementRepository
from semantic_memory.schemas.entities import ResolutionOutcome
from semantic_memory.schemas.execution_plans import PlanAssumption, PlanOp
from semantic_memory.services.identity import IdentityService
from semantic_memory.services.mutation_plan.assumptions import verify_assumptions
from semantic_memory.validation.literals import normalize_object_identity


class _StaleDuringApply(Exception):
    """Internal: assumption broken under lock after prepare-time verify."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class CommitEngine:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._entities = EntityRepository(session)
        self._statements = StatementRepository(session)
        self._ontology = OntologyRepository(session)
        self._identity = IdentityService(session)
        # Test-only hook: raise after N successful ops inside the apply savepoint.
        self.fail_after_ops: int | None = None

    def commit(self, plan: ExecutionPlan, *, actor_id: uuid.UUID) -> ExecutionPlan:
        if plan.status == ExecutionPlanStatus.COMMITTED.value:
            return plan
        if plan.status != ExecutionPlanStatus.READY.value:
            raise ValidationFailedError(
                f"Plan is not READY (status={plan.status})",
                details={"plan_id": str(plan.id), "status": plan.status},
            )

        # Serialize commit for this plan row. populate_existing avoids returning a
        # stale identity-map instance after a concurrent committer finished.
        locked = self._session.scalar(
            select(ExecutionPlan)
            .where(ExecutionPlan.id == plan.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if locked is None:
            raise ValidationFailedError(
                "Unknown execution plan",
                details={"plan_id": str(plan.id)},
            )
        plan = locked
        if plan.status == ExecutionPlanStatus.COMMITTED.value:
            return plan
        if plan.status != ExecutionPlanStatus.READY.value:
            raise ValidationFailedError(
                f"Plan is not READY (status={plan.status})",
                details={"plan_id": str(plan.id), "status": plan.status},
            )

        assumptions = [PlanAssumption.model_validate(item) for item in plan.assumptions_json]
        stale_reason = verify_assumptions(self._session, assumptions)
        if stale_reason is not None:
            plan.status = ExecutionPlanStatus.STALE.value
            plan.error_code = "STALE_ASSUMPTIONS"
            plan.error_message = stale_reason
            plan.result_json = {"stale_reason": stale_reason}
            self._session.flush()
            return plan

        plan.status = ExecutionPlanStatus.COMMITTING.value
        self._session.flush()

        created_entity_ids: list[str] = []
        created_statement_ids: list[str] = []
        upserted_time_event_ids: list[str] = []
        deleted_time_event_ids: list[str] = []
        learning_apply_result: dict[str, Any] = {}
        try:
            with self._session.begin_nested():
                for index, raw_op in enumerate(plan.ops_json):
                    op = PlanOp.model_validate(raw_op)
                    if op.op_type == PlanOpType.CREATE_ENTITY:
                        entity_id = self._apply_create_entity(op.payload, actor_id=actor_id)
                        created_entity_ids.append(str(entity_id))
                    elif op.op_type == PlanOpType.ASSERT_STATEMENT:
                        statement_id = self._apply_assert_statement(
                            op.payload, actor_id=actor_id
                        )
                        created_statement_ids.append(str(statement_id))
                    elif op.op_type == PlanOpType.UPSERT_TIME_EVENT:
                        time_event_id = self._apply_upsert_time_event(
                            op.payload, actor_id=actor_id
                        )
                        upserted_time_event_ids.append(str(time_event_id))
                    elif op.op_type == PlanOpType.DELETE_TIME_EVENT:
                        time_event_id = self._apply_delete_time_event(op.payload)
                        deleted_time_event_ids.append(str(time_event_id))
                    elif op.op_type == PlanOpType.LEARNING_APPLY:
                        from semantic_memory.services.learning.apply import (
                            LearningApplyEngine,
                        )

                        learning_apply_result = LearningApplyEngine(self._session).apply(
                            op.payload
                        )
                    else:
                        raise ValidationFailedError(
                            f"Unsupported plan op: {op.op_type}",
                            details={"op_type": op.op_type},
                        )
                    if self.fail_after_ops is not None and index + 1 >= self.fail_after_ops:
                        raise RuntimeError("injected_commit_failure")
        except _StaleDuringApply as exc:
            plan.status = ExecutionPlanStatus.STALE.value
            plan.error_code = "STALE_ASSUMPTIONS"
            plan.error_message = exc.reason
            plan.result_json = {"stale_reason": exc.reason}
            self._session.flush()
            return plan
        except DomainError as exc:
            plan.status = ExecutionPlanStatus.FAILED.value
            plan.error_code = exc.error_code
            plan.error_message = exc.message
            plan.result_json = {"details": exc.details}
            self._session.flush()
            return plan
        except Exception as exc:  # noqa: BLE001 — record and re-raise after marking failed
            plan.status = ExecutionPlanStatus.FAILED.value
            plan.error_code = "COMMIT_FAILED"
            plan.error_message = str(exc)
            plan.result_json = {
                "created_entity_ids": [],
                "created_statement_ids": [],
                "upserted_time_event_ids": [],
                "deleted_time_event_ids": [],
                "learning_apply": {},
                "rolled_back": True,
            }
            self._session.flush()
            if str(exc) == "injected_commit_failure":
                return plan
            raise

        plan.status = ExecutionPlanStatus.COMMITTED.value
        plan.committed_at = datetime.now(UTC)
        plan.error_code = None
        plan.error_message = None
        plan.result_json = {
            "created_entity_ids": created_entity_ids,
            "created_statement_ids": created_statement_ids,
            "upserted_time_event_ids": upserted_time_event_ids,
            "deleted_time_event_ids": deleted_time_event_ids,
            "learning_apply": learning_apply_result,
        }
        self._session.flush()
        return plan

    def _apply_create_entity(
        self, payload: dict[str, Any], *, actor_id: uuid.UUID
    ) -> uuid.UUID:
        entity_id = uuid.UUID(str(payload["entity_id"]))
        class_id = uuid.UUID(str(payload["class_id"]))
        existing = self._entities.get(entity_id)
        if existing is not None:
            return existing.id

        canonical_name = str(payload["canonical_name"])
        # Serialize identity create path and re-check negative assumption under lock.
        self._entities.acquire_identity_lock(
            class_id=class_id, canonical_name=canonical_name
        )
        resolution = self._identity.resolve(
            canonical_name=canonical_name,
            class_id=class_id,
            adjudicate=False,
        )
        if resolution.outcome != ResolutionOutcome.CREATE:
            raise _StaleDuringApply(
                f"entity_now_exists_under_lock:{canonical_name}:{payload.get('class_key')}"
            )

        entity = self._entities.create(
            canonical_name=canonical_name,
            created_by_actor_id=actor_id,
            entity_id=entity_id,
        )
        self._entities.add_type(
            entity_id=entity.id,
            class_id=class_id,
            asserted_by_actor_id=actor_id,
        )
        for alias in payload.get("aliases") or []:
            self._entities.add_alias(
                entity_id=entity.id,
                alias=str(alias),
                identity_strength=AliasIdentityStrength.SUPPORTING.value,
            )
        ext = payload.get("external_reference")
        if isinstance(ext, dict):
            self._entities.add_external_reference(
                entity_id=entity.id,
                source_system=str(ext["source_system"]),
                external_id=str(ext["external_id"]),
            )
        return entity.id

    def _apply_assert_statement(
        self, payload: dict[str, Any], *, actor_id: uuid.UUID
    ) -> uuid.UUID:
        statement_id = uuid.UUID(str(payload["statement_id"]))
        existing = self._statements.get(statement_id)
        if existing is not None:
            return existing.id

        subject_entity_id = uuid.UUID(str(payload["subject_entity_id"]))
        predicate_id = uuid.UUID(str(payload["predicate_id"]))
        object_entity_id = (
            None
            if payload.get("object_entity_id") is None
            else uuid.UUID(str(payload["object_entity_id"]))
        )
        object_string = payload.get("object_string")
        object_number = (
            None
            if payload.get("object_number") is None
            else Decimal(str(payload["object_number"]))
        )
        object_boolean = payload.get("object_boolean")
        object_datetime = (
            None
            if payload.get("object_datetime") is None
            else datetime.fromisoformat(str(payload["object_datetime"]))
        )
        observed_at = (
            None
            if payload.get("observed_at") is None
            else datetime.fromisoformat(str(payload["observed_at"]))
        )
        valid_from = (
            None
            if payload.get("valid_from") is None
            else datetime.fromisoformat(str(payload["valid_from"]))
        )
        valid_to = (
            None
            if payload.get("valid_to") is None
            else datetime.fromisoformat(str(payload["valid_to"]))
        )
        asserted_at = datetime.fromisoformat(str(payload["asserted_at"]))

        value_kind = self._predicate_value_kind(predicate_id)
        normalized_object = normalize_object_identity(
            value_kind=value_kind,
            object_entity_id=object_entity_id,
            object_string=object_string,
            object_number=object_number,
            object_boolean=object_boolean,
            object_datetime=object_datetime,
            object_json=None,
        )
        self._statements.acquire_assertion_lock(
            subject_entity_id=subject_entity_id,
            predicate_id=predicate_id,
            normalized_object=normalized_object,
            valid_from=valid_from,
            valid_to=valid_to,
        )
        duplicate = self._statements.find_semantic_duplicate(
            subject_entity_id=subject_entity_id,
            predicate_id=predicate_id,
            normalized_object=normalized_object,
            valid_from=valid_from,
            valid_to=valid_to,
        )
        if duplicate is not None:
            return duplicate.id

        row = self._statements.create(
            statement_id=statement_id,
            subject_entity_id=subject_entity_id,
            predicate_id=predicate_id,
            actor_id=actor_id,
            asserted_at=asserted_at,
            normalized_object=normalized_object,
            object_entity_id=object_entity_id,
            object_string=object_string,
            object_number=object_number,
            object_boolean=object_boolean,
            object_datetime=object_datetime,
            observed_at=observed_at,
            valid_from=valid_from,
            valid_to=valid_to,
        )
        return row.id

    def _predicate_value_kind(self, predicate_id: uuid.UUID) -> ValueKind:
        predicate = self._ontology.get_predicate(predicate_id)
        if predicate is None or predicate.current_revision_id is None:
            raise ValidationFailedError(
                "Predicate revision missing for commit",
                details={"predicate_id": str(predicate_id)},
            )
        revision = self._session.get(
            OntologyPredicateRevision, predicate.current_revision_id
        )
        if revision is None:
            raise ValidationFailedError(
                "Predicate revision missing for commit",
                details={"predicate_id": str(predicate_id)},
            )
        return ValueKind(revision.value_kind)

    def _apply_upsert_time_event(
        self, payload: dict[str, Any], *, actor_id: uuid.UUID
    ) -> uuid.UUID:
        from semantic_memory.models.enums import TimeEventPrecision
        from semantic_memory.repositories.time_events import TimeEventRepository
        from semantic_memory.services.time_events.bounds import OccurrenceBounds

        time_event_id = uuid.UUID(str(payload["time_event_id"]))
        entity_ids = [uuid.UUID(str(item)) for item in payload["entity_ids"]]
        if not entity_ids:
            raise ValidationFailedError(
                "TimeEvent commit requires at least one entity association",
                details={"time_event_id": str(time_event_id)},
            )
        for entity_id in entity_ids:
            row = self._entities.get(entity_id)
            if row is None:
                raise _StaleDuringApply(f"entity_not_active:{entity_id}")
        bounds = OccurrenceBounds(
            precision=TimeEventPrecision(str(payload["precision"])),
            start_at=datetime.fromisoformat(str(payload["start_at"])),
            end_at=datetime.fromisoformat(str(payload["end_at"])),
        )
        source_id = (
            None if payload.get("source_id") is None else uuid.UUID(str(payload["source_id"]))
        )
        TimeEventRepository(self._session).upsert(
            time_event_id=time_event_id,
            title=str(payload["title"]),
            description=payload.get("description"),
            bounds=bounds,
            actor_id=actor_id,
            source_id=source_id,
            entity_ids=entity_ids,
        )
        return time_event_id

    def _apply_delete_time_event(self, payload: dict[str, Any]) -> uuid.UUID:
        from semantic_memory.repositories.time_events import TimeEventRepository

        time_event_id = uuid.UUID(str(payload["time_event_id"]))
        TimeEventRepository(self._session).delete(time_event_id)
        return time_event_id
