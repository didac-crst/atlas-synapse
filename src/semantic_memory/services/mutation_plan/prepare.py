"""Prepare constructed intents into immutable READY plans."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session

from semantic_memory.exceptions import (
    DomainError,
    UnknownClassError,
    UnknownPredicateError,
)
from semantic_memory.models import EntityStatus
from semantic_memory.models.enums import ExecutionPlanStatus, PlanOpType, StatementStatus
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.repositories.entities import EntityRepository
from semantic_memory.repositories.ontology import OntologyRepository
from semantic_memory.repositories.statements import StatementRepository
from semantic_memory.schemas.entities import EntityInput, ResolutionOutcome
from semantic_memory.validation.normalization import normalize_text
from semantic_memory.repositories.time_events import TimeEventRepository
from semantic_memory.schemas.execution_plans import (
    PlanAddEntityAliasIntent,
    PlanAddEvidenceIntent,
    PlanAssumption,
    PlanBlocker,
    PlanEnsureSourceIntent,
    PlanEntityIntent,
    PlanIngestSourceContentIntent,
    PlanMergeEntityIntent,
    PlanOp,
    PlanOntologyApplyIntent,
    PlanRepairSupersessionIntent,
    PlanRetractIntent,
    PlanStatementIntent,
    PlanSupersedeIntent,
    PlanTimeEventIntent,
    PrepareConstructedRequest,
)
from semantic_memory.services.identity import IdentityService
from semantic_memory.services.mutation_plan.assumptions import (
    assumption_hash,
    dedupe_assumptions,
    statement_asserted_assumption,
    entity_active_assumption,
    memory_quality_issue_open_assumption,
    negative_external_ref_assumption,
    negative_name_class_assumption,
    statement_supersession_unchanged_assumption,
    ontology_class_assumption,
    ontology_predicate_assumption,
    ontology_proposal_applyable_assumption,
    source_authority_unchanged_assumption,
    source_permission_unchanged_assumption,
    time_event_exists_assumption,
    time_event_unchanged_assumption,
)
from semantic_memory.services.mutation_plan.source_authority import (
    AUTHORITY_KIND_EXCLUSIVE,
    AUTHORITY_META_KEY,
    authority_fingerprint,
    check_source_may_supersede,
    merge_authority_into_metadata,
    require_source_managed_path,
    sanitize_source_permission_metadata,
    source_permission_fingerprint,
    strip_authority_from_metadata,
    validate_authority_assignment,
)
from semantic_memory.repositories.provenance import ProvenanceRepository
from semantic_memory.services.time_events.bounds import normalize_occurrence


class PrepareEngine:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._entities = EntityRepository(session)
        self._ontology = OntologyRepository(session)
        self._statements = StatementRepository(session)
        self._identity = IdentityService(session)
        self._time_events = TimeEventRepository(session)
        self._nested_identity_clients: dict[tuple[str, str, str], str] = {}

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
        self._nested_identity_clients: dict[tuple[str, str, str], str] = {}
        # Final-state cardinality: statements cleared by this plan are excluded.
        exclude_statement_ids = {item.previous_statement_id for item in request.supersedes} | {
            item.statement_id for item in request.retracts
        }

        for entity_item in request.entities:
            self._prepare_entity(
                entity_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
            )

        for retract_item in request.retracts:
            self._prepare_retract(
                retract_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
                actor_id=actor_id,
            )

        for supersede_item in request.supersedes:
            self._prepare_supersede(
                supersede_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
                exclude_statement_ids=exclude_statement_ids,
                actor_id=actor_id,
            )

        for statement_item in request.statements:
            self._prepare_statement(
                statement_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
                exclude_statement_ids=exclude_statement_ids,
                actor_id=actor_id,
            )

        for ontology_item in request.ontology_applies:
            self._prepare_ontology_apply(
                ontology_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
                request_id=request.request_id,
            )

        for source_item in request.sources:
            self._prepare_ensure_source(
                source_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
                actor_id=actor_id,
            )

        for content_item in request.source_contents:
            self._prepare_ingest_source_content(
                content_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
                actor_id=actor_id,
            )

        for evidence_item in request.evidence:
            self._prepare_add_evidence(
                evidence_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
            )

        for merge_item in request.merges:
            self._prepare_merge_entity(
                merge_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
            )

        for alias_item in request.aliases:
            self._prepare_add_entity_alias(
                alias_item,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                client_id_map=client_id_map,
            )

        for repair_item in request.supersession_repairs:
            self._prepare_repair_supersession(
                repair_item,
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

        if not blockers:
            from semantic_memory.services.mutation_plan.authorization import (
                freeze_authorization_assumptions,
                require_plan_authorization,
            )
            from semantic_memory.repositories.actors import ActorRepository

            actor = ActorRepository(self._session).get(actor_id)
            if actor is None:
                blockers.append(
                    PlanBlocker(
                        client_item_id="plan",
                        error_code="UNAUTHORIZED_OPERATION",
                        message="Initiating actor is missing",
                        details={"actor_id": str(actor_id)},
                    )
                )
            else:
                try:
                    require_plan_authorization(self._session, actor=actor, ops=ops)
                    assumptions.extend(
                        freeze_authorization_assumptions(
                            self._session, actor_id=actor_id, ops=ops
                        )
                    )
                except Exception as exc:  # noqa: BLE001
                    error_code = getattr(exc, "error_code", "UNAUTHORIZED_OPERATION")
                    blockers.append(
                        PlanBlocker(
                            client_item_id="plan",
                            error_code=str(error_code),
                            message=getattr(exc, "message", str(exc)),
                            details=dict(getattr(exc, "details", {}) or {}),
                        )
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
        exclude_statement_ids: set[uuid.UUID] | None = None,
        actor_id: uuid.UUID,
    ) -> None:
        metadata = dict(item.metadata or {})
        if AUTHORITY_META_KEY in metadata:
            grant = validate_authority_assignment(
                self._session, actor_id=actor_id, metadata=metadata
            )
            if not grant.ok:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code=grant.error_code or "SOURCE_PERMISSION_DENIED",
                        message=grant.message or "Unauthorized source_authority assignment",
                        details=dict(grant.details or {}),
                    )
                )
                return
            managing = uuid.UUID(str(metadata[AUTHORITY_META_KEY]["managing_source_id"]))
            source = ProvenanceRepository(self._session).get_source(managing)
            assert source is not None
            assumptions.append(
                source_permission_unchanged_assumption(
                    source_id=managing,
                    actor_id=actor_id,
                    permission=source_permission_fingerprint(source),
                )
            )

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
            subject_id = self._resolve_statement_side(
                entity_id=item.subject_entity_id,
                client_item_id=item.subject_client_item_id,
                nested=item.subject,
                client_id_map=client_id_map,
                ops=ops,
                assumptions=assumptions,
                blockers=blockers,
                parent_client_item_id=item.client_item_id,
                field_name="subject",
                force_create=item.force_create_subject,
            )
            if subject_id is None:
                return
            object_entity_id = item.object_entity_id
            if item.object_client_item_id is not None or item.object is not None:
                object_entity_id = self._resolve_statement_side(
                    entity_id=item.object_entity_id,
                    client_item_id=item.object_client_item_id,
                    nested=item.object,
                    client_id_map=client_id_map,
                    ops=ops,
                    assumptions=assumptions,
                    blockers=blockers,
                    parent_client_item_id=item.client_item_id,
                    field_name="object",
                    force_create=item.force_create_object,
                )
                if object_entity_id is None:
                    return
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

        if self._entities.get(subject_id) is not None:
            assumptions.append(entity_active_assumption(subject_id))
        if object_entity_id is not None and self._entities.get(object_entity_id) is not None:
            assumptions.append(entity_active_assumption(object_entity_id))

        # Prepare-time parity checks for resolved entity refs (commit re-validates).
        payload_probe: dict[str, Any] = {
            "subject_entity_id": str(subject_id),
            "predicate_id": str(predicate.id),
            "predicate_key": item.predicate_key,
            "object_entity_id": None if object_entity_id is None else str(object_entity_id),
            "object_string": item.object_string,
            "object_number": None
            if item.object_number is None
            else str(item.object_number),
            "object_boolean": item.object_boolean,
            "object_datetime": None
            if item.object_datetime is None
            else item.object_datetime.isoformat(),
            "object_json": item.object_json,
        }
        # Only validate when subject/object entities already exist (not pending creates).
        subject_ready = self._entities.get(subject_id) is not None
        object_ready = object_entity_id is None or self._entities.get(object_entity_id) is not None
        if subject_ready and object_ready:
            try:
                from semantic_memory.services.mutation_plan.assert_parity import (
                    raise_if_cardinality_conflict,
                    validate_statement_payload,
                )
                from semantic_memory.validation.literals import normalize_object_identity

                value_kind, predicate_key, _ = validate_statement_payload(
                    self._session, payload_probe
                )
                object_number = (
                    None
                    if item.object_number is None
                    else item.object_number
                )
                normalized = normalize_object_identity(
                    value_kind=value_kind,
                    object_entity_id=object_entity_id,
                    object_string=item.object_string,
                    object_number=object_number,
                    object_boolean=item.object_boolean,
                    object_datetime=item.object_datetime,
                    object_json=item.object_json,
                )
                raise_if_cardinality_conflict(
                    self._session,
                    subject_entity_id=subject_id,
                    predicate_id=predicate.id,
                    predicate_key=predicate_key,
                    normalized_object=normalized,
                    valid_from=item.valid_from,
                    valid_to=item.valid_to,
                    exclude_statement_ids=exclude_statement_ids,
                )
            except DomainError as exc:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code=exc.error_code,
                        message=exc.message,
                        details=dict(exc.details or {}),
                    )
                )
                return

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
            "object_json": item.object_json,
            "confidence": None if item.confidence is None else str(item.confidence),
            "metadata": metadata,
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

    def _prepare_retract(
        self,
        item: PlanRetractIntent,
        *,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        client_id_map: dict[str, uuid.UUID],
        actor_id: uuid.UUID,
    ) -> None:
        previous = self._statements.get(item.statement_id)
        if previous is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="UNKNOWN_STATEMENT",
                    message="Unknown statement for retract",
                    details={"statement_id": str(item.statement_id)},
                )
            )
            return
        path_check = require_source_managed_path(previous, source_id=item.source_id)
        if not path_check.ok:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code=path_check.error_code or "SOURCE_AUTHORITY_REQUIRED",
                    message=path_check.message or "Source-managed path required",
                    details=dict(path_check.details or {}),
                )
            )
            return
        if item.source_id is not None:
            auth_check = check_source_may_supersede(
                self._session,
                statement=previous,
                source_id=item.source_id,
                actor_id=actor_id,
            )
            if not auth_check.ok:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code=auth_check.error_code or "SOURCE_AUTHORITY_DENIED",
                        message=auth_check.message or "Source authority denied",
                        details=dict(auth_check.details or {}),
                    )
                )
                return
        if previous.status == StatementStatus.RETRACTED.value:
            # Idempotent retract: still map id, no-op op.
            client_id_map[item.client_item_id] = previous.id
            ops.append(
                PlanOp(
                    op_type=PlanOpType.RETRACT_STATEMENT,
                    client_item_id=item.client_item_id,
                    payload={
                        "statement_id": str(previous.id),
                        "reason": item.reason,
                        "already_retracted": True,
                    },
                )
            )
            return
        if previous.status != StatementStatus.ASSERTED.value:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="INVALID_STATE_TRANSITION",
                    message="Only asserted statements can be retracted",
                    details={
                        "statement_id": str(previous.id),
                        "status": previous.status,
                    },
                )
            )
            return
        assumptions.append(statement_asserted_assumption(previous.id))
        retract_payload: dict[str, Any] = {
            "statement_id": str(previous.id),
            "reason": item.reason,
            "already_retracted": False,
        }
        if item.source_id is not None:
            fingerprint = authority_fingerprint(previous)
            assert fingerprint is not None
            source = ProvenanceRepository(self._session).get_source(item.source_id)
            assert source is not None
            assumptions.append(
                source_authority_unchanged_assumption(
                    statement_id=previous.id,
                    source_id=item.source_id,
                    authority=fingerprint,
                    actor_id=actor_id,
                )
            )
            assumptions.append(
                source_permission_unchanged_assumption(
                    source_id=item.source_id,
                    actor_id=actor_id,
                    permission=source_permission_fingerprint(source),
                )
            )
            retract_payload["source_managed"] = {
                "source_id": str(item.source_id),
                "authority": fingerprint,
                "actor_id": str(actor_id),
            }
        client_id_map[item.client_item_id] = previous.id
        ops.append(
            PlanOp(
                op_type=PlanOpType.RETRACT_STATEMENT,
                client_item_id=item.client_item_id,
                payload=retract_payload,
            )
        )

    def _prepare_ontology_apply(
        self,
        item: PlanOntologyApplyIntent,
        *,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        client_id_map: dict[str, uuid.UUID],
        request_id: uuid.UUID,
    ) -> None:
        from semantic_memory.models.enums import ProposalStatus
        from semantic_memory.services.proposals import ProposalService

        proposals = ProposalService(self._session)
        proposal = proposals._governance.get_proposal(item.proposal_id)
        if proposal is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="UNKNOWN_PROPOSAL",
                    message="Unknown ontology proposal for apply",
                    details={"proposal_id": str(item.proposal_id)},
                )
            )
            return
        if proposal.status == ProposalStatus.ACCEPTED.value:
            client_id_map[item.client_item_id] = proposal.id
            assumptions.append(
                ontology_proposal_applyable_assumption(
                    proposal_id=proposal.id,
                    status=proposal.status,
                    updated_at=proposal.updated_at,
                    already_applied=True,
                )
            )
            ops.append(
                PlanOp(
                    op_type=PlanOpType.APPLY_ONTOLOGY_PROPOSAL,
                    client_item_id=item.client_item_id,
                    payload={
                        "proposal_id": str(proposal.id),
                        "already_applied": True,
                    },
                )
            )
            return
        if proposal.status not in {
            ProposalStatus.SUBMITTED.value,
            ProposalStatus.IN_REVIEW.value,
        }:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="INVALID_STATE_TRANSITION",
                    message="Ontology proposal is not applyable",
                    details={
                        "proposal_id": str(proposal.id),
                        "status": proposal.status,
                    },
                )
            )
            return
        from semantic_memory.models.enums import ProposalType

        try:
            proposals.assert_proposal_applyable(proposal, request_id=request_id)
            proposals._revalidate_before_apply(
                proposal_id=proposal.id,
                proposal_type=ProposalType(proposal.proposal_type),
                payload=proposal.payload,
                request_id=request_id,
            )
        except DomainError as exc:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code=exc.error_code,
                    message=exc.message,
                    details=exc.details or {"proposal_id": str(proposal.id)},
                )
            )
            return

        assumptions.append(
            ontology_proposal_applyable_assumption(
                proposal_id=proposal.id,
                status=proposal.status,
                updated_at=proposal.updated_at,
            )
        )
        client_id_map[item.client_item_id] = proposal.id
        ops.append(
            PlanOp(
                op_type=PlanOpType.APPLY_ONTOLOGY_PROPOSAL,
                client_item_id=item.client_item_id,
                payload={
                    "proposal_id": str(proposal.id),
                    "already_applied": False,
                },
            )
        )

    def _prepare_supersede(
        self,
        item: PlanSupersedeIntent,
        *,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        client_id_map: dict[str, uuid.UUID],
        exclude_statement_ids: set[uuid.UUID],
        actor_id: uuid.UUID,
    ) -> None:
        previous = self._statements.get(item.previous_statement_id)
        if previous is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="UNKNOWN_STATEMENT",
                    message="Unknown statement for supersede",
                    details={"statement_id": str(item.previous_statement_id)},
                )
            )
            return
        if previous.status != StatementStatus.ASSERTED.value:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="INVALID_STATE_TRANSITION",
                    message="Only asserted statements can be superseded",
                    details={
                        "statement_id": str(previous.id),
                        "status": previous.status,
                    },
                )
            )
            return

        path_check = require_source_managed_path(previous, source_id=item.source_id)
        if not path_check.ok:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code=path_check.error_code or "SOURCE_AUTHORITY_REQUIRED",
                    message=path_check.message or "Source-managed path required",
                    details=dict(path_check.details or {}),
                )
            )
            return

        source_authority_payload: dict[str, Any] | None = None
        if item.source_id is not None:
            auth_check = check_source_may_supersede(
                self._session,
                statement=previous,
                source_id=item.source_id,
                actor_id=actor_id,
            )
            if not auth_check.ok:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code=auth_check.error_code or "SOURCE_AUTHORITY_DENIED",
                        message=auth_check.message or "Source authority denied",
                        details=dict(auth_check.details or {}),
                    )
                )
                return
            fingerprint = authority_fingerprint(previous)
            assert fingerprint is not None
            source = ProvenanceRepository(self._session).get_source(item.source_id)
            assert source is not None
            assumptions.append(
                source_authority_unchanged_assumption(
                    statement_id=previous.id,
                    source_id=item.source_id,
                    authority=fingerprint,
                    actor_id=actor_id,
                )
            )
            assumptions.append(
                source_permission_unchanged_assumption(
                    source_id=item.source_id,
                    actor_id=actor_id,
                    permission=source_permission_fingerprint(source),
                )
            )
            source_authority_payload = {
                "source_id": str(item.source_id),
                "authority": fingerprint,
                "actor_id": str(actor_id),
            }

        predicate = self._ontology.get_predicate(previous.predicate_id)
        if predicate is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code=UnknownPredicateError.error_code,
                    message="Predicate missing for superseded statement",
                    details={"predicate_id": str(previous.predicate_id)},
                )
            )
            return
        assumptions.append(statement_asserted_assumption(previous.id))
        assumptions.append(
            ontology_predicate_assumption(
                predicate.id,
                predicate.key,
                revision_id=predicate.current_revision_id,
            )
        )

        object_entity_id = item.object_entity_id
        if item.object_client_item_id is not None:
            try:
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

        # Inherit unspecified object/temporal fields from previous (final intended state).
        object_string = (
            item.object_string if item.object_string is not None else previous.object_string
        )
        object_number = (
            item.object_number if item.object_number is not None else previous.object_number
        )
        object_boolean = (
            item.object_boolean if item.object_boolean is not None else previous.object_boolean
        )
        object_datetime = (
            item.object_datetime if item.object_datetime is not None else previous.object_datetime
        )
        object_json = item.object_json if item.object_json is not None else previous.object_json
        if object_entity_id is None and item.object_client_item_id is None:
            # Only inherit entity object when no override object field was provided.
            overrides = [
                item.object_string,
                item.object_number,
                item.object_boolean,
                item.object_datetime,
                item.object_json,
            ]
            if all(value is None for value in overrides):
                object_entity_id = previous.object_entity_id

        observed_at = item.observed_at if item.observed_at is not None else previous.observed_at
        # Temporal: if any of valid_from/valid_to set on intent, use intent values
        # (including explicit null via model - we only override when field provided).
        # PlanSupersedeIntent can't distinguish omitted vs null easily without fields_set;
        # treat None as inherit.
        valid_from = item.valid_from if item.valid_from is not None else previous.valid_from
        valid_to = item.valid_to if item.valid_to is not None else previous.valid_to
        confidence = item.confidence if item.confidence is not None else previous.confidence
        metadata = (
            dict(item.metadata)
            if item.metadata is not None
            else dict(previous.metadata_json or {})
        )
        if item.source_id is not None:
            # Authorized source-managed path: preserve exclusive ownership.
            metadata = merge_authority_into_metadata(
                metadata,
                managing_source_id=item.source_id,
                kind=AUTHORITY_KIND_EXCLUSIVE,
            )
        else:
            # Ordinary supersede must not silently transfer assertion ownership.
            metadata = strip_authority_from_metadata(metadata)

        replacement_id = uuid.uuid4()
        payload_probe: dict[str, Any] = {
            "subject_entity_id": str(previous.subject_entity_id),
            "predicate_id": str(previous.predicate_id),
            "predicate_key": predicate.key,
            "object_entity_id": None if object_entity_id is None else str(object_entity_id),
            "object_string": object_string,
            "object_number": None if object_number is None else str(object_number),
            "object_boolean": object_boolean,
            "object_datetime": None
            if object_datetime is None
            else object_datetime.isoformat(),
            "object_json": object_json,
        }
        try:
            from semantic_memory.services.mutation_plan.assert_parity import (
                raise_if_cardinality_conflict,
                validate_statement_payload,
            )
            from semantic_memory.validation.literals import normalize_object_identity

            value_kind, predicate_key, _ = validate_statement_payload(
                self._session, payload_probe
            )
            normalized = normalize_object_identity(
                value_kind=value_kind,
                object_entity_id=object_entity_id,
                object_string=object_string,
                object_number=object_number,
                object_boolean=object_boolean,
                object_datetime=object_datetime,
                object_json=object_json,
            )
            raise_if_cardinality_conflict(
                self._session,
                subject_entity_id=previous.subject_entity_id,
                predicate_id=previous.predicate_id,
                predicate_key=predicate_key,
                normalized_object=normalized,
                valid_from=valid_from,
                valid_to=valid_to,
                exclude_statement_ids=exclude_statement_ids,
            )
        except DomainError as exc:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code=exc.error_code,
                    message=exc.message,
                    details=dict(exc.details or {}),
                )
            )
            return

        assumptions.append(entity_active_assumption(previous.subject_entity_id))
        if object_entity_id is not None:
            assumptions.append(entity_active_assumption(object_entity_id))

        client_id_map[item.client_item_id] = replacement_id
        supersede_payload: dict[str, Any] = {
            "previous_statement_id": str(previous.id),
            "statement_id": str(replacement_id),
            "subject_entity_id": str(previous.subject_entity_id),
            "predicate_id": str(previous.predicate_id),
            "predicate_key": predicate.key,
            "namespace_key": "core",
            "object_entity_id": None
            if object_entity_id is None
            else str(object_entity_id),
            "object_string": object_string,
            "object_number": None if object_number is None else str(object_number),
            "object_boolean": object_boolean,
            "object_datetime": None
            if object_datetime is None
            else object_datetime.isoformat(),
            "object_json": object_json,
            "confidence": None if confidence is None else str(confidence),
            "metadata": metadata,
            "observed_at": None if observed_at is None else observed_at.isoformat(),
            "valid_from": None if valid_from is None else valid_from.isoformat(),
            "valid_to": None if valid_to is None else valid_to.isoformat(),
            "asserted_at": datetime.now(UTC).isoformat(),
        }
        if source_authority_payload is not None:
            supersede_payload["source_managed"] = source_authority_payload
        ops.append(
            PlanOp(
                op_type=PlanOpType.SUPERSEDE_STATEMENT,
                client_item_id=item.client_item_id,
                payload=supersede_payload,
            )
        )

    def _prepare_ensure_source(
        self,
        item: PlanEnsureSourceIntent,
        *,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        client_id_map: dict[str, uuid.UUID],
        actor_id: uuid.UUID,
    ) -> None:
        from semantic_memory.schemas.identity import IdentityResolutionOutcome
        from semantic_memory.services.source_identity import SourceIdentityService

        if item.source_id is None and not (
            (item.source_system and item.external_id)
            or item.content_hash
            or item.uri
            or item.title
        ):
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="VALIDATION_FAILED",
                    message="Source requires identity fields",
                    details={},
                )
            )
            return
        identity = SourceIdentityService(self._session).resolve(
            source_system=item.source_system,
            external_id=item.external_id,
            source_id=item.source_id,
        )
        if identity.resolution == IdentityResolutionOutcome.AMBIGUOUS:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="AMBIGUOUS_SOURCE",
                    message="Multiple sources share this provenance identity",
                    details={
                        "external_id": item.external_id,
                        "canonical_source_system": identity.canonical_source_system,
                    },
                )
            )
            return
        existing_source = None
        if identity.resolution == IdentityResolutionOutcome.MATCH and identity.source is not None:
            source_id = identity.source.id
            create = False
            existing_source = identity.source
        elif item.source_id is not None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="UNKNOWN_SOURCE",
                    message="Unknown source_id for ensure",
                    details={"source_id": str(item.source_id)},
                )
            )
            return
        else:
            source_id = uuid.uuid4()
            create = True

        if existing_source is not None:
            from semantic_memory.services.mutation_plan.source_authority import (
                actor_may_manage_source,
            )

            manage = actor_may_manage_source(
                self._session, actor_id=actor_id, source_id=existing_source.id
            )
            if not manage.ok:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code=manage.error_code or "SOURCE_PERMISSION_DENIED",
                        message=manage.message or "Source management permission denied",
                        details=dict(manage.details or {}),
                    )
                )
                return

        perm_check = sanitize_source_permission_metadata(
            self._session,
            actor_id=actor_id,
            source=existing_source,
            metadata=dict(item.metadata or {}),
            creating=create,
        )
        if not perm_check.ok:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code=perm_check.error_code or "SOURCE_PERMISSION_DENIED",
                    message=perm_check.message or "Source permission metadata rejected",
                    details=dict(perm_check.details or {}),
                )
            )
            return
        cleaned_metadata = dict((perm_check.details or {}).get("metadata") or item.metadata or {})

        if existing_source is not None:
            assumptions.append(
                source_permission_unchanged_assumption(
                    source_id=existing_source.id,
                    actor_id=actor_id,
                    permission=source_permission_fingerprint(existing_source),
                )
            )

        client_id_map[item.client_item_id] = source_id
        ops.append(
            PlanOp(
                op_type=PlanOpType.ENSURE_SOURCE,
                client_item_id=item.client_item_id,
                payload={
                    "source_id": str(source_id),
                    "create": create,
                    "source_system": item.source_system,
                    "external_id": item.external_id,
                    "uri": item.uri,
                    "title": item.title,
                    "content_hash": item.content_hash,
                    "entity_id": None if item.entity_id is None else str(item.entity_id),
                    "metadata": cleaned_metadata,
                },
            )
        )

    def _prepare_ingest_source_content(
        self,
        item: PlanIngestSourceContentIntent,
        *,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        client_id_map: dict[str, uuid.UUID],
        actor_id: uuid.UUID,
    ) -> None:
        source_id = item.source_id
        pending_same_plan = False
        if item.source_client_item_id is not None:
            mapped = client_id_map.get(item.source_client_item_id)
            if mapped is None and source_id is None:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code="UNRESOLVED_CLIENT_REF",
                        message=f"Unknown source_client_item_id '{item.source_client_item_id}'",
                        details={},
                    )
                )
                return
            if mapped is not None:
                source_id = mapped
                pending_same_plan = ProvenanceRepository(self._session).get_source(mapped) is None
        if source_id is None and not (item.source_system and item.external_id):
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="VALIDATION_FAILED",
                    message="Ingest requires source_id, source_client_item_id, or external identity",
                    details={},
                )
            )
            return
        if source_id is None and item.source_system and item.external_id:
            from semantic_memory.services.source_identity import SourceIdentityService
            from semantic_memory.schemas.identity import IdentityResolutionOutcome

            identity = SourceIdentityService(self._session).resolve(
                source_system=item.source_system,
                external_id=item.external_id,
            )
            if identity.resolution == IdentityResolutionOutcome.MATCH and identity.source is not None:
                source_id = identity.source.id
            elif identity.resolution == IdentityResolutionOutcome.AMBIGUOUS:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code="AMBIGUOUS_SOURCE",
                        message="Multiple sources share this provenance identity",
                        details={"external_id": item.external_id},
                    )
                )
                return
        if source_id is not None and not pending_same_plan:
            existing = ProvenanceRepository(self._session).get_source(source_id)
            if existing is not None:
                from semantic_memory.services.mutation_plan.source_authority import (
                    actor_may_manage_source,
                    source_permission_fingerprint,
                )

                manage = actor_may_manage_source(
                    self._session, actor_id=actor_id, source_id=source_id
                )
                if not manage.ok:
                    blockers.append(
                        PlanBlocker(
                            client_item_id=item.client_item_id,
                            error_code=manage.error_code or "SOURCE_PERMISSION_DENIED",
                            message=manage.message
                            or "Actor is not authorized to ingest into this source",
                            details=dict(manage.details or {}),
                        )
                    )
                    return
                assumptions.append(
                    source_permission_unchanged_assumption(
                        source_id=source_id,
                        actor_id=actor_id,
                        permission=source_permission_fingerprint(existing),
                    )
                )
        revision_id = uuid.uuid4()
        client_id_map[item.client_item_id] = revision_id
        ops.append(
            PlanOp(
                op_type=PlanOpType.INGEST_SOURCE_CONTENT,
                client_item_id=item.client_item_id,
                payload={
                    "revision_id": str(revision_id),
                    "source_id": None if source_id is None else str(source_id),
                    "source_system": item.source_system,
                    "external_id": item.external_id,
                    "document_entity_id": None
                    if item.document_entity_id is None
                    else str(item.document_entity_id),
                    "content": item.content,
                    "content_format": item.content_format,
                    "canonical_format": item.canonical_format,
                    "metadata": dict(item.metadata or {}),
                },
            )
        )

    def _prepare_merge_entity(
        self,
        item: PlanMergeEntityIntent,
        *,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        client_id_map: dict[str, uuid.UUID],
    ) -> None:
        if item.source_entity_id == item.target_entity_id:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="VALIDATION_FAILED",
                    message="source_entity_id and target_entity_id must differ",
                    details={
                        "source_entity_id": str(item.source_entity_id),
                        "target_entity_id": str(item.target_entity_id),
                    },
                )
            )
            return
        source = self._entities.get(item.source_entity_id)
        target = self._entities.get(item.target_entity_id)
        if source is None or source.status != EntityStatus.ACTIVE.value:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="UNKNOWN_ENTITY",
                    message="Source entity missing or inactive for merge",
                    details={"source_entity_id": str(item.source_entity_id)},
                )
            )
            return
        if target is None or target.status != EntityStatus.ACTIVE.value:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="UNKNOWN_ENTITY",
                    message="Target entity missing or inactive for merge",
                    details={"target_entity_id": str(item.target_entity_id)},
                )
            )
            return
        from semantic_memory.services.entities import EntityService

        blocked = EntityService(self._session).unsupported_merge_references(source.id)
        learning = blocked.get("learning") or {}
        functional = blocked.get("functional") or {}
        if (
            blocked.get("time_event_association_count")
            or any(learning.values())
            or any(functional.values())
        ):
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="VALIDATION_FAILED",
                    message=(
                        "Unsafe merge rejected: source has TimeEvent, Learning, "
                        "or other functional references that will not be remapped"
                    ),
                    details=blocked,
                )
            )
            return
        effects = EntityService(self._session).freeze_merge_effects(
            source_entity_id=source.id, target_entity_id=target.id
        )
        assumptions.append(entity_active_assumption(source.id))
        assumptions.append(entity_active_assumption(target.id))
        client_id_map[item.client_item_id] = target.id
        ops.append(
            PlanOp(
                op_type=PlanOpType.MERGE_ENTITY,
                client_item_id=item.client_item_id,
                payload=dict(effects),
            )
        )

    def _prepare_add_entity_alias(
        self,
        item: PlanAddEntityAliasIntent,
        *,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        client_id_map: dict[str, uuid.UUID],
    ) -> None:
        entity = self._entities.get(item.entity_id)
        if entity is None or entity.status != EntityStatus.ACTIVE.value:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="UNKNOWN_ENTITY",
                    message="Entity missing or inactive for alias",
                    details={"entity_id": str(item.entity_id)},
                )
            )
            return
        alias = item.alias.strip()
        if not alias:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="VALIDATION_FAILED",
                    message="Alias must contain non-whitespace characters",
                    details={"alias": item.alias},
                )
            )
            return
        if self._entities.alias_exists_on_other_entity(alias=alias, entity_id=entity.id):
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="DUPLICATE_ENTITY",
                    message=f"Alias '{alias}' already belongs to another entity",
                    details={"alias": alias, "entity_id": str(entity.id)},
                )
            )
            return
        assumptions.append(entity_active_assumption(entity.id))
        client_id_map[item.client_item_id] = entity.id
        ops.append(
            PlanOp(
                op_type=PlanOpType.ADD_ENTITY_ALIAS,
                client_item_id=item.client_item_id,
                payload={
                    "entity_id": str(entity.id),
                    "alias": alias,
                    "identity_strength": item.identity_strength.value,
                },
            )
        )

    def _prepare_add_evidence(
        self,
        item: PlanAddEvidenceIntent,
        *,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        client_id_map: dict[str, uuid.UUID],
    ) -> None:
        statement_id = item.statement_id
        if item.statement_client_item_id is not None:
            mapped = client_id_map.get(item.statement_client_item_id)
            if mapped is None and statement_id is None:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code="UNRESOLVED_CLIENT_REF",
                        message=(
                            f"Unknown statement_client_item_id "
                            f"'{item.statement_client_item_id}'"
                        ),
                        details={},
                    )
                )
                return
            if mapped is not None:
                statement_id = mapped
        if statement_id is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="VALIDATION_FAILED",
                    message="Evidence requires statement_id or statement_client_item_id",
                    details={},
                )
            )
            return
        existing = self._statements.get(statement_id)
        if existing is None and item.statement_client_item_id is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="UNKNOWN_STATEMENT",
                    message="Unknown statement for evidence",
                    details={"statement_id": str(statement_id)},
                )
            )
            return
        if existing is not None:
            assumptions.append(statement_asserted_assumption(existing.id))

        source_id = item.source_id
        if item.source_client_item_id is not None:
            mapped = client_id_map.get(item.source_client_item_id)
            if mapped is None and source_id is None:
                blockers.append(
                    PlanBlocker(
                        client_item_id=item.client_item_id,
                        error_code="UNRESOLVED_CLIENT_REF",
                        message=f"Unknown source_client_item_id '{item.source_client_item_id}'",
                        details={},
                    )
                )
                return
            if mapped is not None:
                source_id = mapped
        if source_id is None and not (item.source_system and item.external_id):
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="VALIDATION_FAILED",
                    message="Evidence requires source identity",
                    details={},
                )
            )
            return

        evidence_id = uuid.uuid4()
        client_id_map[item.client_item_id] = evidence_id
        ops.append(
            PlanOp(
                op_type=PlanOpType.ADD_EVIDENCE,
                client_item_id=item.client_item_id,
                payload={
                    "evidence_id": str(evidence_id),
                    "statement_id": str(statement_id),
                    "source_id": None if source_id is None else str(source_id),
                    "source_system": item.source_system,
                    "external_id": item.external_id,
                    "excerpt": item.excerpt,
                    "locator": item.locator,
                    # Explicit: evidence never confers authority.
                    "grants_authority": False,
                },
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
                timezone=item.timezone,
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

    def _resolve_statement_side(
        self,
        *,
        entity_id: uuid.UUID | None,
        client_item_id: str | None,
        nested: EntityInput | None,
        client_id_map: dict[str, uuid.UUID],
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        parent_client_item_id: str,
        field_name: str,
        force_create: bool = False,
    ) -> uuid.UUID | None:
        if nested is None:
            return self._resolve_ref(
                entity_id=entity_id,
                client_item_id=client_item_id,
                client_id_map=client_id_map,
                field_name=field_name,
            )
        if nested.entity_id is not None:
            row = self._entities.get(nested.entity_id)
            if row is None or row.status != EntityStatus.ACTIVE.value:
                blockers.append(
                    PlanBlocker(
                        client_item_id=parent_client_item_id,
                        error_code="UNKNOWN_ENTITY",
                        message=f"Unknown {field_name} entity",
                        details={"entity_id": str(nested.entity_id)},
                    )
                )
                return None
            return nested.entity_id

        class_key = nested.class_key
        canonical_name = nested.canonical_name
        namespace_key = nested.namespace_key or "core"
        if not class_key or not canonical_name:
            blockers.append(
                PlanBlocker(
                    client_item_id=parent_client_item_id,
                    error_code="VALIDATION_FAILED",
                    message=f"Nested {field_name} requires canonical_name and class_key",
                    details={},
                )
            )
            return None
        ontology_class = self._ontology.get_class_by_key(
            namespace_key=namespace_key, class_key=class_key
        )
        if ontology_class is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=parent_client_item_id,
                    error_code=UnknownClassError.error_code,
                    message=f"Unknown class: {class_key}",
                    details={"class_key": class_key, "namespace_key": namespace_key},
                )
            )
            return None
        assumptions.append(
            ontology_class_assumption(
                ontology_class.id,
                class_key,
                revision_id=ontology_class.current_revision_id,
            )
        )
        ext = nested.external_refs[0] if nested.external_refs else None
        if ext is not None:
            existing = self._entities.find_by_external_reference(
                source_system=ext.source_system, external_id=ext.external_id
            )
            if existing is not None:
                assumptions.append(entity_active_assumption(existing.id))
                return existing.id
            assumptions.append(
                negative_external_ref_assumption(
                    source_system=ext.source_system, external_id=ext.external_id
                )
            )
        if force_create:
            intern_key = (namespace_key, class_key, normalize_text(canonical_name))
            existing_client = self._nested_identity_clients.get(intern_key)
            if existing_client is not None:
                return client_id_map[existing_client]
            nested_client = f"nested:{parent_client_item_id}:{field_name}"
            new_id = uuid.uuid4()
            client_id_map[nested_client] = new_id
            self._nested_identity_clients[intern_key] = nested_client
            ops.append(
                PlanOp(
                    op_type=PlanOpType.CREATE_ENTITY,
                    client_item_id=nested_client,
                    payload={
                        "entity_id": str(new_id),
                        "canonical_name": canonical_name,
                        "class_id": str(ontology_class.id),
                        "class_key": class_key,
                        "namespace_key": namespace_key,
                        "aliases": list(nested.aliases),
                        "external_reference": None if ext is None else ext.model_dump(mode="json"),
                        "force_create": True,
                    },
                )
            )
            return new_id
        resolution = self._identity.resolve(
            canonical_name=canonical_name,
            class_id=ontology_class.id,
            external_source_system=None if ext is None else ext.source_system,
            external_id=None if ext is None else ext.external_id,
            adjudicate=False,
        )
        if resolution.outcome == ResolutionOutcome.AMBIGUOUS:
            blockers.append(
                PlanBlocker(
                    client_item_id=parent_client_item_id,
                    error_code="AMBIGUOUS_ENTITY",
                    message=(
                        f"Nested {field_name} identity is ambiguous; "
                        "submit a new prepare with a chosen entity_id"
                    ),
                    details={
                        "side": field_name,
                        "canonical_name": canonical_name,
                        "class_key": class_key,
                        "candidates": [
                            {
                                "id": str(c.id),
                                "canonical_name": c.canonical_name,
                                "match_reason": c.match_reason,
                            }
                            for c in resolution.candidates
                        ],
                    },
                )
            )
            return None
        if resolution.outcome == ResolutionOutcome.REUSE and resolution.entity is not None:
            assumptions.append(entity_active_assumption(resolution.entity.id))
            return resolution.entity.id

        intern_key = (namespace_key, class_key, normalize_text(canonical_name))
        existing_client = self._nested_identity_clients.get(intern_key)
        if existing_client is not None:
            return client_id_map[existing_client]

        nested_client = f"nested:{parent_client_item_id}:{field_name}"
        new_id = uuid.uuid4()
        client_id_map[nested_client] = new_id
        self._nested_identity_clients[intern_key] = nested_client
        assumptions.append(
            negative_name_class_assumption(
                canonical_name=canonical_name,
                class_key=class_key,
                class_id=ontology_class.id,
                namespace_key=namespace_key,
            )
        )
        ops.append(
            PlanOp(
                op_type=PlanOpType.CREATE_ENTITY,
                client_item_id=nested_client,
                payload={
                    "entity_id": str(new_id),
                    "canonical_name": canonical_name,
                    "class_id": str(ontology_class.id),
                    "class_key": class_key,
                    "namespace_key": namespace_key,
                    "aliases": list(nested.aliases),
                    "external_reference": None if ext is None else ext.model_dump(mode="json"),
                },
            )
        )
        return new_id

    def _prepare_repair_supersession(
        self,
        item: PlanRepairSupersessionIntent,
        *,
        ops: list[PlanOp],
        assumptions: list[PlanAssumption],
        blockers: list[PlanBlocker],
        client_id_map: dict[str, uuid.UUID],
    ) -> None:
        from semantic_memory.models.enums import (
            MemoryQualityIssueStatus,
            MemoryQualityIssueType,
        )
        from semantic_memory.models.memory_quality import MemoryQualityIssue
        from semantic_memory.services.memory_quality.repair import (
            SupersessionIntegrityRepairService,
        )

        issue = self._session.get(MemoryQualityIssue, item.issue_id)
        if issue is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="UNKNOWN_MEMORY_QUALITY_ISSUE",
                    message="Unknown memory quality issue",
                    details={"issue_id": str(item.issue_id)},
                )
            )
            return
        if issue.status != MemoryQualityIssueStatus.OPEN.value:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="INVALID_STATE_TRANSITION",
                    message="Memory quality issue is not open",
                    details={"issue_id": str(issue.id), "status": issue.status},
                )
            )
            return
        if issue.issue_type != MemoryQualityIssueType.SUPERSESSION_INTEGRITY.value:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="VALIDATION_FAILED",
                    message="Only supersession_integrity issues can be repaired here",
                    details={"issue_id": str(issue.id), "issue_type": issue.issue_type},
                )
            )
            return
        if issue.statement_id is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="VALIDATION_FAILED",
                    message="Issue has no statement_id to repair",
                    details={"issue_id": str(issue.id)},
                )
            )
            return
        target = self._statements.get(issue.statement_id)
        successor = self._statements.get(item.successor_statement_id)
        if target is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="UNKNOWN_STATEMENT",
                    message="Unknown statement for repair",
                    details={"statement_id": str(issue.statement_id)},
                )
            )
            return
        if successor is None:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="UNKNOWN_STATEMENT",
                    message="Unknown successor statement",
                    details={"statement_id": str(item.successor_statement_id)},
                )
            )
            return
        repair = SupersessionIntegrityRepairService(self._session)
        if not repair._findings_for_statement(target.id):
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code="VALIDATION_FAILED",
                    message="Issue is no longer applicable; no repair prepared",
                    details={"issue_id": str(issue.id), "statement_id": str(target.id)},
                )
            )
            return
        try:
            repair._validate_successor_edge(
                target=target,
                successor=successor,
                request_id=uuid.uuid4(),
            )
        except DomainError as exc:
            blockers.append(
                PlanBlocker(
                    client_item_id=item.client_item_id,
                    error_code=exc.error_code,
                    message=exc.message,
                    details=dict(exc.details or {}),
                )
            )
            return

        previous_status = target.status
        previous_successor = target.superseded_by_statement_id
        assumptions.append(memory_quality_issue_open_assumption(issue.id))
        assumptions.append(
            statement_supersession_unchanged_assumption(
                statement_id=target.id,
                status=previous_status,
                superseded_by_statement_id=previous_successor,
            )
        )
        client_id_map[item.client_item_id] = target.id
        ops.append(
            PlanOp(
                op_type=PlanOpType.REPAIR_SUPERSESSION_INTEGRITY,
                client_item_id=item.client_item_id,
                payload={
                    "issue_id": str(issue.id),
                    "statement_id": str(target.id),
                    "successor_statement_id": str(successor.id),
                    "previous_status": previous_status,
                    "previous_successor_statement_id": None
                    if previous_successor is None
                    else str(previous_successor),
                    "apply_status": StatementStatus.SUPERSEDED.value,
                },
            )
        )
