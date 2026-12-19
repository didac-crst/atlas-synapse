"""Decision-free commit applicator for READY execution plans."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from semantic_memory.config import Settings, get_settings
from semantic_memory.exceptions import DomainError, ValidationFailedError
from semantic_memory.models import OntologyPredicateRevision, Statement
from semantic_memory.models.enums import (
    AliasIdentityStrength,
    Cardinality,
    ExecutionPlanStatus,
    OperationStatus,
    PlanOpType,
    StatementStatus,
    ValueKind,
)
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.repositories.entities import EntityRepository
from semantic_memory.repositories.ontology import OntologyRepository
from semantic_memory.repositories.operations import OperationLogRepository
from semantic_memory.repositories.statements import StatementRepository
from semantic_memory.schemas.entities import ResolutionOutcome
from semantic_memory.schemas.execution_plans import PlanAssumption, PlanOp
from semantic_memory.services.identity import IdentityService
from semantic_memory.services.mutation_plan.assert_parity import (
    normalize_plan_datetimes,
    predicate_cardinality,
    raise_if_cardinality_conflict,
    validate_statement_payload,
)
from semantic_memory.services.mutation_plan.assumptions import verify_assumptions
from semantic_memory.services.redaction import prepare_audit_payload
from semantic_memory.validation.literals import normalize_object_identity


class _StaleDuringApply(Exception):
    """Internal: assumption broken under lock after prepare-time verify."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class PlanCommitAudit:
    """Audit envelope recorded in the same DB transaction as the plan terminal status."""

    operation_name: str
    request_id: uuid.UUID
    idempotency_key: str
    trace_id: uuid.UUID | None = None


class CommitEngine:
    def __init__(self, session: Session, settings: Settings | None = None) -> None:
        self._session = session
        self._settings = settings or get_settings()
        self._entities = EntityRepository(session)
        self._statements = StatementRepository(session)
        self._ontology = OntologyRepository(session)
        self._identity = IdentityService(session)
        self._operations = OperationLogRepository(session)
        # Test-only hook: raise after N successful ops inside the apply savepoint.
        self.fail_after_ops: int | None = None

    def commit(
        self,
        plan: ExecutionPlan,
        *,
        actor_id: uuid.UUID,
        audit: PlanCommitAudit | None = None,
    ) -> ExecutionPlan:
        if plan.status == ExecutionPlanStatus.COMMITTED.value:
            return plan
        if plan.status != ExecutionPlanStatus.READY.value:
            raise ValidationFailedError(
                f"Plan is not READY (status={plan.status})",
                details={"plan_id": str(plan.id), "status": plan.status},
            )
        _reject_dry_run_plan_commit(plan)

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
        _reject_dry_run_plan_commit(plan)

        assumptions = [PlanAssumption.model_validate(item) for item in plan.assumptions_json]
        stale_reason = verify_assumptions(self._session, assumptions)
        if stale_reason is not None:
            unauthorized = stale_reason.startswith("authorization_revoked:")
            plan.status = (
                ExecutionPlanStatus.FAILED.value
                if unauthorized
                else ExecutionPlanStatus.STALE.value
            )
            plan.error_code = (
                "UNAUTHORIZED_OPERATION" if unauthorized else "STALE_ASSUMPTIONS"
            )
            plan.error_message = stale_reason
            plan.result_json = {
                "stale_reason": None if unauthorized else stale_reason,
                "authorization_reason": stale_reason if unauthorized else None,
            }
            self._finalize_audit(plan, actor_id=actor_id, audit=audit)
            self._session.flush()
            return plan

        plan.status = ExecutionPlanStatus.COMMITTING.value
        self._session.flush()

        created_entity_ids: list[str] = []
        created_statement_ids: list[str] = []
        superseded_statement_ids: list[str] = []
        retracted_statement_ids: list[str] = []
        upserted_time_event_ids: list[str] = []
        deleted_time_event_ids: list[str] = []
        learning_apply_result: dict[str, Any] = {}
        ensured_source_ids: list[str] = []
        ingested_revision_ids: list[str] = []
        added_evidence_ids: list[str] = []
        repaired_statement_ids: list[str] = []
        repaired_issue_ids: list[str] = []
        # Actual ids after apply (may differ from prepare client_id_map on reuse).
        resolved_client_ids: dict[str, str] = {}
        try:
            with self._session.begin_nested():
                for index, raw_op in enumerate(plan.ops_json):
                    op = PlanOp.model_validate(raw_op)
                    if op.op_type == PlanOpType.CREATE_ENTITY:
                        entity_id = self._apply_create_entity(op.payload, actor_id=actor_id)
                        created_entity_ids.append(str(entity_id))
                        if op.client_item_id:
                            resolved_client_ids[op.client_item_id] = str(entity_id)
                    elif op.op_type == PlanOpType.ASSERT_STATEMENT:
                        statement_id = self._apply_assert_statement(
                            op.payload, actor_id=actor_id
                        )
                        created_statement_ids.append(str(statement_id))
                        if op.client_item_id:
                            resolved_client_ids[op.client_item_id] = str(statement_id)
                    elif op.op_type == PlanOpType.SUPERSEDE_STATEMENT:
                        new_id, prev_id = self._apply_supersede_statement(
                            op.payload, actor_id=actor_id
                        )
                        created_statement_ids.append(str(new_id))
                        superseded_statement_ids.append(str(prev_id))
                        if op.client_item_id:
                            resolved_client_ids[op.client_item_id] = str(new_id)
                    elif op.op_type == PlanOpType.RETRACT_STATEMENT:
                        retracted_id = self._apply_retract_statement(
                            op.payload, actor_id=actor_id
                        )
                        retracted_statement_ids.append(str(retracted_id))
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
                    elif op.op_type == PlanOpType.APPLY_ONTOLOGY_PROPOSAL:
                        self._apply_ontology_proposal(op.payload, actor_id=actor_id)
                    elif op.op_type == PlanOpType.ENSURE_SOURCE:
                        source_id = self._apply_ensure_source(op.payload, actor_id=actor_id)
                        ensured_source_ids.append(str(source_id))
                        if op.client_item_id:
                            resolved_client_ids[op.client_item_id] = str(source_id)
                    elif op.op_type == PlanOpType.INGEST_SOURCE_CONTENT:
                        revision_id = self._apply_ingest_source_content(
                            op.payload, actor_id=actor_id
                        )
                        ingested_revision_ids.append(str(revision_id))
                        if op.client_item_id:
                            resolved_client_ids[op.client_item_id] = str(revision_id)
                    elif op.op_type == PlanOpType.ADD_EVIDENCE:
                        evidence_id = self._apply_add_evidence(
                            op.payload, actor_id=actor_id
                        )
                        added_evidence_ids.append(str(evidence_id))
                        if op.client_item_id:
                            resolved_client_ids[op.client_item_id] = str(evidence_id)
                    elif op.op_type == PlanOpType.MERGE_ENTITY:
                        target_id = self._apply_merge_entity(op.payload)
                        if op.client_item_id:
                            resolved_client_ids[op.client_item_id] = str(target_id)
                    elif op.op_type == PlanOpType.ADD_ENTITY_ALIAS:
                        entity_id = self._apply_add_entity_alias(op.payload)
                        if op.client_item_id:
                            resolved_client_ids[op.client_item_id] = str(entity_id)
                    elif op.op_type == PlanOpType.REPAIR_SUPERSESSION_INTEGRITY:
                        statement_id = self._apply_repair_supersession(op.payload)
                        repaired_statement_ids.append(str(statement_id))
                        repaired_issue_ids.append(str(op.payload["issue_id"]))
                        if op.client_item_id:
                            resolved_client_ids[op.client_item_id] = str(statement_id)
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
            self._finalize_audit(plan, actor_id=actor_id, audit=audit)
            self._session.flush()
            return plan
        except DomainError as exc:
            plan.status = ExecutionPlanStatus.FAILED.value
            plan.error_code = exc.error_code
            plan.error_message = exc.message
            plan.result_json = {"details": exc.details}
            self._finalize_audit(plan, actor_id=actor_id, audit=audit)
            self._session.flush()
            return plan
        except Exception as exc:  # noqa: BLE001 — record and re-raise after marking failed
            plan.status = ExecutionPlanStatus.FAILED.value
            plan.error_code = "COMMIT_FAILED"
            plan.error_message = str(exc)
            plan.result_json = {
                "created_entity_ids": [],
                "created_statement_ids": [],
                "superseded_statement_ids": [],
                "retracted_statement_ids": [],
                "upserted_time_event_ids": [],
                "deleted_time_event_ids": [],
                "learning_apply": {},
                "rolled_back": True,
            }
            self._finalize_audit(plan, actor_id=actor_id, audit=audit)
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
            "superseded_statement_ids": superseded_statement_ids,
            "retracted_statement_ids": retracted_statement_ids,
            "upserted_time_event_ids": upserted_time_event_ids,
            "deleted_time_event_ids": deleted_time_event_ids,
            "ensured_source_ids": ensured_source_ids,
            "ingested_revision_ids": ingested_revision_ids,
            "added_evidence_ids": added_evidence_ids,
            "resolved_client_ids": resolved_client_ids,
            "repaired_statement_ids": repaired_statement_ids,
            "repaired_issue_ids": repaired_issue_ids,
            "learning_apply": learning_apply_result,
        }
        # Audit row is written before flush so COMMITTED + operation_log share one txn.
        operation_id = self._finalize_audit(plan, actor_id=actor_id, audit=audit)
        if repaired_issue_ids:
            self._close_repaired_issues(
                repaired_issue_ids,
                actor_id=actor_id,
                operation_id=operation_id,
            )
        self._session.flush()
        return plan

    def _close_repaired_issues(
        self,
        issue_ids: list[str],
        *,
        actor_id: uuid.UUID,
        operation_id: uuid.UUID | None,
    ) -> None:
        from semantic_memory.models.enums import MemoryQualityResolution
        from semantic_memory.repositories.memory_quality import MemoryQualityRepository
        from semantic_memory.services.memory_quality.service import MemoryQualityService

        issues = MemoryQualityRepository(self._session)
        quality = MemoryQualityService(self._session)
        for raw in issue_ids:
            issue = issues.get(uuid.UUID(str(raw)))
            if issue is None:
                continue
            quality.mark_resolved_after_repair(
                issue=issue,
                actor_id=actor_id,
                operation_id=operation_id,
                resolution=MemoryQualityResolution.STRUCTURAL_REPAIR,
            )

    def _finalize_audit(
        self,
        plan: ExecutionPlan,
        *,
        actor_id: uuid.UUID,
        audit: PlanCommitAudit | None,
    ) -> uuid.UUID | None:
        if audit is None:
            return None
        if plan.status not in {
            ExecutionPlanStatus.COMMITTED.value,
            ExecutionPlanStatus.FAILED.value,
            ExecutionPlanStatus.STALE.value,
        }:
            return None
        request_payload = prepare_audit_payload(
            {
                "plan_id": str(plan.id),
                "commit_request_id": str(audit.request_id),
                "idempotency_key": audit.idempotency_key,
            },
            mode=self._settings.raw_payload_retention,
        )
        op = self._operations.start(
            actor_id=actor_id,
            operation_name=audit.operation_name,
            request_id=audit.request_id,
            trace_id=audit.trace_id,
            idempotency_key=audit.idempotency_key,
            request_payload=request_payload,
        )
        if plan.status == ExecutionPlanStatus.COMMITTED.value:
            self._operations.finish(
                op,
                status=OperationStatus.SUCCESS,
                response_payload=prepare_audit_payload(
                    plan.result_json or {},
                    mode=self._settings.raw_payload_retention,
                ),
            )
        else:
            self._operations.finish(
                op,
                status=OperationStatus.REJECTED,
                error_code=plan.error_code,
                error_message=plan.error_message,
                response_payload=prepare_audit_payload(
                    plan.result_json or {},
                    mode=self._settings.raw_payload_retention,
                ),
            )
        return op.id

    def _lock_statement(self, statement_id: uuid.UUID) -> Statement | None:
        return self._session.scalar(
            select(Statement)
            .where(Statement.id == statement_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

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
        if not payload.get("force_create"):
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

        from semantic_memory.services.mutation_plan.source_authority import (
            validate_authority_assignment,
        )

        early_meta = (
            payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}
        )
        grant = validate_authority_assignment(
            self._session, actor_id=actor_id, metadata=early_meta
        )
        if not grant.ok:
            raise _StaleDuringApply(
                f"source_permission_denied:{statement_id}:{grant.error_code}"
            )

        payload = normalize_plan_datetimes(payload)
        value_kind, predicate_key, _revision_id = validate_statement_payload(
            self._session, payload
        )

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
        object_datetime = payload.get("object_datetime")
        if isinstance(object_datetime, str):
            object_datetime = datetime.fromisoformat(object_datetime)
        object_json = payload.get("object_json")
        observed_at = payload.get("observed_at")
        if isinstance(observed_at, str):
            observed_at = datetime.fromisoformat(observed_at)
        valid_from = payload.get("valid_from")
        if isinstance(valid_from, str):
            valid_from = datetime.fromisoformat(valid_from)
        valid_to = payload.get("valid_to")
        if isinstance(valid_to, str):
            valid_to = datetime.fromisoformat(valid_to)
        asserted_at = payload.get("asserted_at")
        if isinstance(asserted_at, str):
            asserted_at = datetime.fromisoformat(asserted_at)
        assert isinstance(asserted_at, datetime)
        confidence = (
            None if payload.get("confidence") is None else Decimal(str(payload["confidence"]))
        )
        metadata = payload.get("metadata") if isinstance(payload.get("metadata"), dict) else {}

        normalized_object = normalize_object_identity(
            value_kind=value_kind,
            object_entity_id=object_entity_id,
            object_string=object_string,
            object_number=object_number,
            object_boolean=object_boolean,
            object_datetime=object_datetime,
            object_json=object_json,
        )
        cardinality = predicate_cardinality(self._session, predicate_id)
        if cardinality == Cardinality.ONE:
            self._statements.acquire_predicate_lock(
                subject_entity_id=subject_entity_id,
                predicate_id=predicate_id,
            )
        else:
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

        # Commit re-check under lock: never quietly dual-assert cardinality-ONE.
        raise_if_cardinality_conflict(
            self._session,
            subject_entity_id=subject_entity_id,
            predicate_id=predicate_id,
            predicate_key=predicate_key,
            normalized_object=normalized_object,
            valid_from=valid_from,
            valid_to=valid_to,
        )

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
            object_json=object_json,
            observed_at=observed_at,
            valid_from=valid_from,
            valid_to=valid_to,
            confidence=confidence,
            metadata=metadata,
        )
        # MQ inspect is intentionally NOT run inside commit apply: prepare decides;
        # commit verifies and applies only plan ops. Diagnostics run after COMMITTED
        # (separate, non-semantic) if configured by the plan service.
        return row.id

    def _apply_supersede_statement(
        self, payload: dict[str, Any], *, actor_id: uuid.UUID
    ) -> tuple[uuid.UUID, uuid.UUID]:
        previous_id = uuid.UUID(str(payload["previous_statement_id"]))
        previous = self._lock_statement(previous_id)
        if previous is None:
            raise ValidationFailedError(
                "Unknown statement for supersede",
                details={"statement_id": str(previous_id)},
            )
        if previous.status != StatementStatus.ASSERTED.value:
            raise _StaleDuringApply(f"statement_not_asserted:{previous_id}:{previous.status}")

        from semantic_memory.services.mutation_plan.source_authority import (
            authority_fingerprint,
            check_source_may_supersede,
            require_source_managed_path,
        )

        source_managed = payload.get("source_managed")
        managed_source_id: uuid.UUID | None = None
        if isinstance(source_managed, dict) and source_managed.get("source_id"):
            managed_source_id = uuid.UUID(str(source_managed["source_id"]))

        path_check = require_source_managed_path(previous, source_id=managed_source_id)
        if not path_check.ok:
            raise _StaleDuringApply(
                f"source_authority_path:{previous_id}:{path_check.error_code}"
            )

        if managed_source_id is not None:
            assert isinstance(source_managed, dict)
            expected = source_managed.get("authority")
            current = authority_fingerprint(previous)
            if expected != current:
                raise _StaleDuringApply(f"source_authority_changed:{previous_id}")
            actor_raw = source_managed.get("actor_id")
            actor_for_source = (
                actor_id if actor_raw is None else uuid.UUID(str(actor_raw))
            )
            check = check_source_may_supersede(
                self._session,
                statement=previous,
                source_id=managed_source_id,
                actor_id=actor_for_source,
            )
            if not check.ok:
                raise _StaleDuringApply(
                    f"source_authority_denied:{previous_id}:{check.error_code}"
                )

        # Clear slot before creating replacement (final-state cardinality).
        previous.status = StatementStatus.SUPERSEDED.value
        self._session.flush()

        new_id = self._apply_assert_statement(payload, actor_id=actor_id)
        previous.superseded_by_statement_id = new_id
        self._session.flush()
        return new_id, previous_id

    def _apply_retract_statement(
        self, payload: dict[str, Any], *, actor_id: uuid.UUID | None = None
    ) -> uuid.UUID:
        from semantic_memory.services.mutation_plan.source_authority import (
            authority_fingerprint,
            check_source_may_supersede,
            require_source_managed_path,
        )

        statement_id = uuid.UUID(str(payload["statement_id"]))
        row = self._lock_statement(statement_id)
        if row is None:
            raise ValidationFailedError(
                "Unknown statement for retract",
                details={"statement_id": str(statement_id)},
            )
        if payload.get("already_retracted") or row.status == StatementStatus.RETRACTED.value:
            return row.id
        if row.status != StatementStatus.ASSERTED.value:
            raise _StaleDuringApply(f"statement_not_asserted:{statement_id}:{row.status}")

        source_managed = payload.get("source_managed")
        managed_source_id: uuid.UUID | None = None
        if isinstance(source_managed, dict) and source_managed.get("source_id"):
            managed_source_id = uuid.UUID(str(source_managed["source_id"]))

        path_check = require_source_managed_path(row, source_id=managed_source_id)
        if not path_check.ok:
            raise _StaleDuringApply(
                f"source_authority_path:{statement_id}:{path_check.error_code}"
            )
        if managed_source_id is not None:
            assert isinstance(source_managed, dict)
            expected = source_managed.get("authority")
            current = authority_fingerprint(row)
            if expected != current:
                raise _StaleDuringApply(f"source_authority_changed:{statement_id}")
            actor_raw = source_managed.get("actor_id")
            actor_for_source = (
                actor_id
                if actor_raw is None
                else uuid.UUID(str(actor_raw))
            )
            if actor_for_source is None:
                raise _StaleDuringApply(f"source_authority_denied:{statement_id}:missing_actor")
            check = check_source_may_supersede(
                self._session,
                statement=row,
                source_id=managed_source_id,
                actor_id=actor_for_source,
            )
            if not check.ok:
                raise _StaleDuringApply(
                    f"source_authority_denied:{statement_id}:{check.error_code}"
                )

        reason = payload.get("reason")
        if reason:
            meta = dict(row.metadata_json or {})
            meta["retract_reason"] = reason
            row.metadata_json = meta
        self._statements.mark_retracted(row)
        return row.id

    def _apply_ensure_source(
        self, payload: dict[str, Any], *, actor_id: uuid.UUID
    ) -> uuid.UUID:
        from semantic_memory.repositories.provenance import (
            ProvenanceRepository,
            hash_source_content,
        )
        from semantic_memory.services.mutation_plan.source_authority import (
            SOURCE_AUTHORIZED_ACTORS_KEY,
            sanitize_source_permission_metadata,
        )
        from semantic_memory.services.source_identity import SourceIdentityService

        source_id = uuid.UUID(str(payload["source_id"]))
        repo = ProvenanceRepository(self._session)
        existing = repo.get_source(source_id)
        metadata = dict(payload.get("metadata") or {})
        if existing is not None:
            if SOURCE_AUTHORIZED_ACTORS_KEY in metadata:
                check = sanitize_source_permission_metadata(
                    self._session,
                    actor_id=actor_id,
                    source=existing,
                    metadata=metadata,
                    creating=False,
                )
                if not check.ok:
                    raise ValidationFailedError(
                        check.message or "Source permission update denied",
                        details=dict(check.details or {}),
                    )
                cleaned = dict((check.details or {}).get("metadata") or metadata)
                repo.merge_source_metadata(
                    existing,
                    {SOURCE_AUTHORIZED_ACTORS_KEY: cleaned[SOURCE_AUTHORIZED_ACTORS_KEY]},
                    allow_permission_keys=True,
                )
            return existing.id
        if not payload.get("create"):
            raise ValidationFailedError(
                "Source missing at commit",
                details={"source_id": str(source_id)},
            )
        identity = SourceIdentityService(self._session).resolve(
            source_system=payload.get("source_system"),
            external_id=payload.get("external_id"),
            source_id=None,
        )
        if identity.source is not None:
            # Peer created first under race — treat as reuse if identity matches.
            return identity.source.id
        content_hash = payload.get("content_hash") or hash_source_content(
            identity.canonical_source_system or payload.get("source_system"),
            payload.get("external_id"),
            payload.get("uri"),
            payload.get("title"),
        )
        create_check = sanitize_source_permission_metadata(
            self._session,
            actor_id=actor_id,
            source=None,
            metadata=metadata,
            creating=True,
        )
        if not create_check.ok:
            raise ValidationFailedError(
                create_check.message or "Invalid source permission metadata",
                details=dict(create_check.details or {}),
            )
        cleaned_meta = dict((create_check.details or {}).get("metadata") or metadata)
        entity_id = payload.get("entity_id")
        row = repo.create_source(
            source_id=source_id,
            created_by_actor_id=actor_id,
            source_system=payload.get("source_system"),
            canonical_source_system=identity.canonical_source_system,
            external_id=payload.get("external_id"),
            uri=payload.get("uri"),
            title=payload.get("title"),
            content_hash=content_hash,
            entity_id=None if entity_id is None else uuid.UUID(str(entity_id)),
            metadata_json=cleaned_meta,
        )
        return row.id

    def _apply_ingest_source_content(
        self, payload: dict[str, Any], *, actor_id: uuid.UUID
    ) -> uuid.UUID:
        from semantic_memory.schemas.provenance import (
            IngestSourceContentRequest,
            SourceInput,
        )
        from semantic_memory.services.provenance import ProvenanceService

        source_kwargs: dict[str, Any] = {}
        if payload.get("source_id"):
            source_kwargs["source_id"] = uuid.UUID(str(payload["source_id"]))
        if payload.get("source_system"):
            source_kwargs["source_system"] = payload["source_system"]
        if payload.get("external_id"):
            source_kwargs["external_id"] = payload["external_id"]
        request = IngestSourceContentRequest(
            actor_key="__plan__",  # unused by body
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            source=SourceInput(**source_kwargs),
            document_entity_id=(
                None
                if payload.get("document_entity_id") is None
                else uuid.UUID(str(payload["document_entity_id"]))
            ),
            content=str(payload["content"]),
            content_format=payload.get("content_format") or "text",
            canonical_format=payload.get("canonical_format") or "markdown",
            metadata=dict(payload.get("metadata") or {}),
        )
        result = ProvenanceService(self._session)._ingest_source_content_body(
            request=request, actor_id=actor_id
        )
        return result.revision.id

    def _apply_add_evidence(
        self, payload: dict[str, Any], *, actor_id: uuid.UUID
    ) -> uuid.UUID:
        from semantic_memory.schemas.provenance import AddEvidenceRequest, SourceInput
        from semantic_memory.services.provenance import ProvenanceService

        source_kwargs: dict[str, Any] = {}
        if payload.get("source_id"):
            source_kwargs["source_id"] = uuid.UUID(str(payload["source_id"]))
        if payload.get("source_system"):
            source_kwargs["source_system"] = payload["source_system"]
        if payload.get("external_id"):
            source_kwargs["external_id"] = payload["external_id"]
        request = AddEvidenceRequest(
            actor_key="__plan__",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            statement_id=uuid.UUID(str(payload["statement_id"])),
            source=SourceInput(**source_kwargs),
            excerpt=payload.get("excerpt"),
            locator=payload.get("locator"),
        )
        result = ProvenanceService(self._session)._add_evidence_body(
            request=request, actor_id=actor_id
        )
        # Evidence never mutates statement.source_authority.
        return result.evidence.id

    def _apply_merge_entity(self, payload: dict[str, Any]) -> uuid.UUID:
        from semantic_memory.services.entities import EntityService

        if "statement_rewrites" not in payload or "alias_transfers" not in payload:
            raise ValidationFailedError(
                "MERGE_ENTITY commit requires a frozen rewrite payload",
                details={"source_entity_id": payload.get("source_entity_id")},
            )
        try:
            return EntityService(self._session).apply_frozen_merge(payload)
        except ValidationFailedError as exc:
            if "changed" in (exc.message or "").lower() or "missing" in (exc.message or "").lower():
                raise _StaleDuringApply(exc.message) from exc
            raise

    def _apply_add_entity_alias(self, payload: dict[str, Any]) -> uuid.UUID:
        from semantic_memory.models.enums import AliasIdentityStrength
        from semantic_memory.schemas.entities import AddEntityAliasRequest
        from semantic_memory.services.entities import EntityService

        strength_raw = payload.get("identity_strength") or AliasIdentityStrength.SUPPORTING.value
        request = AddEntityAliasRequest(
            actor_key="__plan__",
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            entity_id=uuid.UUID(str(payload["entity_id"])),
            alias=str(payload["alias"]),
            identity_strength=AliasIdentityStrength(str(strength_raw)),
        )
        result = EntityService(self._session)._add_entity_alias_body(request=request)
        return result.id

    def _apply_repair_supersession(self, payload: dict[str, Any]) -> uuid.UUID:
        """Apply a frozen supersession-edge repair. No detector decisions."""
        statement_id = uuid.UUID(str(payload["statement_id"]))
        successor_id = uuid.UUID(str(payload["successor_statement_id"]))
        row = self._lock_statement(statement_id)
        successor = self._lock_statement(successor_id)
        if row is None or successor is None:
            raise ValidationFailedError(
                "Unknown statement for supersession repair",
                details={
                    "statement_id": str(statement_id),
                    "successor_statement_id": str(successor_id),
                },
            )
        expected_status = str(payload.get("previous_status"))
        expected_succ = payload.get("previous_successor_statement_id")
        current_succ = (
            None
            if row.superseded_by_statement_id is None
            else str(row.superseded_by_statement_id)
        )
        if row.status != expected_status or current_succ != (
            None if expected_succ is None else str(expected_succ)
        ):
            raise _StaleDuringApply(f"supersession_edge_changed:{statement_id}")
        row.status = str(payload.get("apply_status") or StatementStatus.SUPERSEDED.value)
        row.superseded_by_statement_id = successor.id
        self._session.flush()
        return row.id

    def _apply_ontology_proposal(
        self, payload: dict[str, Any], *, actor_id: uuid.UUID
    ) -> uuid.UUID:
        from semantic_memory.models.enums import ProposalStatus
        from semantic_memory.models.governance import OntologyProposal
        from semantic_memory.services.proposals import ProposalService

        proposal_id = uuid.UUID(str(payload["proposal_id"]))
        locked = self._session.scalar(
            select(OntologyProposal)
            .where(OntologyProposal.id == proposal_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if locked is None:
            raise ValidationFailedError(
                "Unknown ontology proposal for apply",
                details={"proposal_id": str(proposal_id)},
            )
        if payload.get("already_applied") or locked.status == ProposalStatus.ACCEPTED.value:
            return locked.id
        if locked.status not in {
            ProposalStatus.SUBMITTED.value,
            ProposalStatus.IN_REVIEW.value,
        }:
            raise _StaleDuringApply(
                f"ontology_proposal_not_applyable:{proposal_id}:{locked.status}"
            )
        ProposalService(self._session).execute_apply(
            proposal_id=proposal_id,
            actor_id=actor_id,
            request_id=uuid.uuid4(),
        )
        return proposal_id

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


def _reject_dry_run_plan_commit(plan: ExecutionPlan) -> None:
    """Dry-run previews are operational records, not commit authorizations."""
    if bool((plan.intent_json or {}).get("dry_run")):
        raise ValidationFailedError(
            "dry-run preview plans cannot be committed; discard the plan "
            "or stage a new explicit plan",
            details={"plan_id": str(plan.id), "dry_run": True},
        )
