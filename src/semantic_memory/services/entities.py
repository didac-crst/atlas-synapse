"""Entity application service."""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from semantic_memory.exceptions import (
    DuplicateEntityError,
    InvalidStateTransitionError,
    UnknownClassError,
    UnknownEntityError,
    ValidationFailedError,
)
from semantic_memory.models import Entity, EntityStatus
from semantic_memory.models.capabilities import Capability
from semantic_memory.models.enums import AliasIdentityStrength
from semantic_memory.repositories.entities import EntityRepository
from semantic_memory.repositories.ontology import OntologyRepository
from semantic_memory.repositories.statements import StatementRepository
from semantic_memory.schemas.conflicts import MergeEntityRequest, MergeEntityResponse
from semantic_memory.schemas.entities import (
    AddEntityAliasRequest,
    CreateEntityRequest,
    CreateEntityResponse,
    EntityAliasEntry,
    EntityInput,
    EntityResponse,
    EntityTypeResponse,
    ExternalReferenceResponse,
    ResolutionOutcome,
)
from semantic_memory.schemas.identity import (
    EvidenceStrength,
    IdentityAction,
    IdentityEvidence,
    IdentityResolutionOutcome,
    IdentityResolutionResult,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.identity import IdentityService, ResolutionResult
from semantic_memory.services.identity_write import log_write_side_resolution
from semantic_memory.services.mutations import MutationRunner
from semantic_memory.validation.normalization import normalize_text


@dataclass(frozen=True)
class WriteSideResolution:
    """Result of resolving one statement side for a write."""

    entity_id: uuid.UUID | None
    identity: IdentityResolutionResult | None
    clarify: bool
    created: bool = False


class EntityService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._actors = ActorService(session)
        self._entities = EntityRepository(session)
        self._ontology = OntologyRepository(session)
        self._statements = StatementRepository(session)
        self._identity = IdentityService(session)
        self._mutations = MutationRunner(session)

    def get(self, entity_id: uuid.UUID) -> EntityResponse:
        entity = self._entities.get(entity_id)
        if entity is None:
            raise UnknownEntityError(
                f"Entity {entity_id} was not found",
                details={"entity_id": str(entity_id)},
            )
        return self._to_entity_response(entity)

    def create_entity(self, request: CreateEntityRequest) -> CreateEntityResponse:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        return self._mutations.run(
            actor=actor,
            operation_name="create_entity",
            request=request,
            response_model=CreateEntityResponse,
            constraint_name="entity_write",
            execute=lambda: self._create_entity_body(request=request, actor_id=actor.id),
        )

    def merge_entity(self, request: MergeEntityRequest) -> MergeEntityResponse:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        return self._mutations.run(
            actor=actor,
            operation_name="merge_entity",
            request=request,
            response_model=MergeEntityResponse,
            constraint_name="entity_merge",
            execute=lambda: self._merge_entity_body(request=request),
        )

    def add_entity_alias(self, request: AddEntityAliasRequest) -> EntityResponse:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        return self._mutations.run(
            actor=actor,
            operation_name="add_entity_alias",
            request=request,
            response_model=EntityResponse,
            constraint_name="entity_write",
            execute=lambda: self._add_entity_alias_body(request=request),
        )

    def resolve_or_clarify_for_write(
        self,
        *,
        entity_id: uuid.UUID | None = None,
        entity_input: EntityInput | None = None,
        actor_id: uuid.UUID,
        request_id: uuid.UUID,
        side: str = "entity",
        force_create: bool = False,
    ) -> WriteSideResolution:
        """Resolve-or-clarify primitive for statement subject/object writes.

        MATCH reuses; AMBIGUOUS returns clarify without insert; NO_MATCH creates
        when class context is present. Callers that must avoid side effects when
        another side clarifies should wrap this in a savepoint.

        This is the only supported path for unresolved identities on statement
        writes. Callers must not resolve or create entities themselves.
        ``force_create`` is reserved for write-clarification resume (create_new).
        """
        result = self._resolve_or_clarify_for_write(
            entity_id=entity_id,
            entity_input=entity_input,
            actor_id=actor_id,
            request_id=request_id,
            force_create=force_create,
        )
        identity = result.identity
        log_write_side_resolution(
            side=side,
            resolution=None if identity is None else identity.resolution.value,
            action=None if identity is None else identity.action.value,
            clarify=result.clarify,
            entity_created=result.created,
            entity_id=result.entity_id,
            decision_basis=None if identity is None else identity.decision_basis,
            request_id=request_id,
        )
        return result

    def _resolve_or_clarify_for_write(
        self,
        *,
        entity_id: uuid.UUID | None = None,
        entity_input: EntityInput | None = None,
        actor_id: uuid.UUID,
        request_id: uuid.UUID,
        force_create: bool = False,
    ) -> WriteSideResolution:
        if entity_id is not None and entity_input is not None:
            raise ValidationFailedError(
                "Provide only one of entity_id or entity_input",
                details={},
                request_id=str(request_id),
            )
        if entity_id is None and entity_input is None:
            raise ValidationFailedError(
                "Provide entity_id or entity_input",
                details={},
                request_id=str(request_id),
            )

        has_input_id = entity_input is not None and entity_input.entity_id is not None
        if entity_id is not None or has_input_id:
            resolved_id = entity_id if entity_id is not None else entity_input.entity_id  # type: ignore[union-attr]
            assert resolved_id is not None
            return self._resolution_for_provided_id(
                entity_id=resolved_id,
                request_id=request_id,
            )

        assert entity_input is not None
        assert entity_input.canonical_name is not None
        assert entity_input.class_key is not None

        ontology_class = self._ontology.get_class_by_key(
            namespace_key=entity_input.namespace_key,
            class_key=entity_input.class_key,
        )
        if ontology_class is None:
            raise UnknownClassError(
                f"Unknown class '{entity_input.namespace_key}:{entity_input.class_key}'",
                details={
                    "namespace_key": entity_input.namespace_key,
                    "class_key": entity_input.class_key,
                },
                request_id=str(request_id),
            )

        if force_create:
            return self._force_create_from_input(
                entity_input=entity_input,
                actor_id=actor_id,
                request_id=request_id,
                class_id=ontology_class.id,
            )

        primary_ref = entity_input.external_refs[0] if entity_input.external_refs else None
        resolution = self._identity.resolve_for_create(
            canonical_name=entity_input.canonical_name,
            class_id=ontology_class.id,
            external_source_system=None if primary_ref is None else primary_ref.source_system,
            external_id=None if primary_ref is None else primary_ref.external_id,
            acquire_lock=lambda: self._entities.acquire_identity_lock(
                class_id=ontology_class.id,
                canonical_name=entity_input.canonical_name or "",
            ),
        )
        identity = resolution.identity

        if resolution.outcome == ResolutionOutcome.AMBIGUOUS:
            return WriteSideResolution(
                entity_id=None,
                identity=identity,
                clarify=True,
                created=False,
            )

        if resolution.outcome == ResolutionOutcome.REUSE:
            assert resolution.entity is not None
            return WriteSideResolution(
                entity_id=resolution.entity.id,
                identity=identity,
                clarify=False,
                created=False,
            )

        create_request = CreateEntityRequest(
            actor_key="__write_side__",
            request_id=request_id,
            idempotency_key=str(uuid.uuid4()),
            canonical_name=entity_input.canonical_name,
            class_key=entity_input.class_key,
            namespace_key=entity_input.namespace_key,
            aliases=list(entity_input.aliases),
            external_reference=primary_ref,
        )
        entity = self._create_new_entity(
            request=create_request,
            actor_id=actor_id,
            class_id=ontology_class.id,
        )
        for extra_ref in entity_input.external_refs[1:]:
            self._entities.add_external_reference(
                entity_id=entity.id,
                source_system=extra_ref.source_system,
                external_id=extra_ref.external_id,
                uri=extra_ref.uri,
                label=extra_ref.label,
            )
        if identity is not None:
            identity = identity.model_copy(
                update={
                    "entity_id": entity.id,
                    "action": IdentityAction.CREATE,
                }
            )
        return WriteSideResolution(
            entity_id=entity.id,
            identity=identity,
            clarify=False,
            created=True,
        )

    def _force_create_from_input(
        self,
        *,
        entity_input: EntityInput,
        actor_id: uuid.UUID,
        request_id: uuid.UUID,
        class_id: uuid.UUID,
    ) -> WriteSideResolution:
        assert entity_input.canonical_name is not None
        assert entity_input.class_key is not None
        primary_ref = entity_input.external_refs[0] if entity_input.external_refs else None
        create_request = CreateEntityRequest(
            actor_key="__write_side__",
            request_id=request_id,
            idempotency_key=str(uuid.uuid4()),
            canonical_name=entity_input.canonical_name,
            class_key=entity_input.class_key,
            namespace_key=entity_input.namespace_key,
            aliases=list(entity_input.aliases),
            external_reference=primary_ref,
        )
        self._entities.acquire_identity_lock(
            class_id=class_id,
            canonical_name=entity_input.canonical_name,
        )
        entity = self._create_new_entity(
            request=create_request,
            actor_id=actor_id,
            class_id=class_id,
        )
        for extra_ref in entity_input.external_refs[1:]:
            self._entities.add_external_reference(
                entity_id=entity.id,
                source_system=extra_ref.source_system,
                external_id=extra_ref.external_id,
                uri=extra_ref.uri,
                label=extra_ref.label,
            )
        identity = IdentityResolutionResult(
            resolution=IdentityResolutionOutcome.NO_MATCH,
            action=IdentityAction.CREATE,
            entity_id=entity.id,
            decision_basis="write_clarification_create_new",
            no_candidate=True,
            reasons=[
                IdentityEvidence(
                    signal="write_clarification_create_new",
                    strength=EvidenceStrength.DECISIVE,
                    value=entity_input.canonical_name,
                    evidence_refs=[f"entity:{entity.id}"],
                )
            ],
        )
        return WriteSideResolution(
            entity_id=entity.id,
            identity=identity,
            clarify=False,
            created=True,
        )

    def _resolution_for_provided_id(
        self,
        *,
        entity_id: uuid.UUID,
        request_id: uuid.UUID,
    ) -> WriteSideResolution:
        entity = self._entities.get(entity_id)
        if entity is None or entity.status != EntityStatus.ACTIVE.value:
            raise UnknownEntityError(
                f"Entity {entity_id} was not found or is inactive",
                details={"entity_id": str(entity_id)},
                request_id=str(request_id),
            )
        identity = IdentityResolutionResult(
            resolution=IdentityResolutionOutcome.MATCH,
            action=IdentityAction.REUSE,
            entity_id=entity.id,
            decision_basis="provided_entity_id",
            reasons=[
                IdentityEvidence(
                    signal="provided_entity_id",
                    strength=EvidenceStrength.DECISIVE,
                    value=str(entity.id),
                    evidence_refs=[f"entity:{entity.id}"],
                )
            ],
        )
        return WriteSideResolution(
            entity_id=entity.id,
            identity=identity,
            clarify=False,
            created=False,
        )

    def _add_entity_alias_body(self, *, request: AddEntityAliasRequest) -> EntityResponse:
        entity = self._entities.get(request.entity_id)
        if entity is None or entity.status != EntityStatus.ACTIVE.value:
            raise UnknownEntityError(
                f"Entity {request.entity_id} was not found or is inactive",
                details={"entity_id": str(request.entity_id)},
                request_id=str(request.request_id),
            )
        alias = request.alias.strip()
        if not normalize_text(alias):
            raise ValidationFailedError(
                "Alias must contain non-whitespace characters",
                details={"alias": request.alias},
                request_id=str(request.request_id),
            )
        if self._entities.alias_exists_on_other_entity(alias=alias, entity_id=entity.id):
            raise DuplicateEntityError(
                f"Alias '{alias}' already belongs to another entity",
                details={"alias": alias, "entity_id": str(entity.id)},
                request_id=str(request.request_id),
            )
        self._entities.ensure_alias(
            entity_id=entity.id,
            alias=alias,
            identity_strength=request.identity_strength.value,
        )
        return self._to_entity_response(entity)

    def _merge_entity_body(self, *, request: MergeEntityRequest) -> MergeEntityResponse:
        if request.source_entity_id == request.target_entity_id:
            raise ValidationFailedError(
                "source_entity_id and target_entity_id must differ",
                details={
                    "source_entity_id": str(request.source_entity_id),
                    "target_entity_id": str(request.target_entity_id),
                },
                request_id=str(request.request_id),
            )
        blocked = self.unsupported_merge_references(request.source_entity_id)
        if blocked.get("time_event_association_count"):
            raise ValidationFailedError(
                "Entity has TimeEvent associations; reassign or remove them "
                "before merge/delete (RESTRICT)",
                details={
                    "entity_id": str(request.source_entity_id),
                    "time_event_association_count": blocked["time_event_association_count"],
                },
                request_id=str(request.request_id),
            )
        learning_refs = blocked.get("learning") or {}
        if any(learning_refs.values()):
            raise ValidationFailedError(
                "Entity has Learning dependencies; resolve LearningItems / "
                "scope targets / enrollments before merge (RESTRICT)",
                details={
                    "entity_id": str(request.source_entity_id),
                    "learning": learning_refs,
                },
                request_id=str(request.request_id),
            )
        functional = blocked.get("functional") or {}
        if any(functional.values()):
            raise ValidationFailedError(
                "Entity has functional references that merge will not silently "
                "remap (source links, external refs, assessments, ingestion)",
                details={
                    "entity_id": str(request.source_entity_id),
                    "functional": functional,
                },
                request_id=str(request.request_id),
            )
        self._entities.acquire_merge_locks(
            entity_ids=[request.source_entity_id, request.target_entity_id]
        )
        # Reload under locks so concurrent merges cannot race on stale identity-map rows.
        source = self._entities.get(request.source_entity_id, populate_existing=True)
        target = self._entities.get(request.target_entity_id, populate_existing=True)
        if source is None:
            raise UnknownEntityError(
                f"Source entity {request.source_entity_id} was not found",
                details={"source_entity_id": str(request.source_entity_id)},
                request_id=str(request.request_id),
            )
        if target is None or target.status != EntityStatus.ACTIVE.value:
            raise UnknownEntityError(
                f"Target entity {request.target_entity_id} was not found or is inactive",
                details={"target_entity_id": str(request.target_entity_id)},
                request_id=str(request.request_id),
            )
        if source.status != EntityStatus.ACTIVE.value:
            raise InvalidStateTransitionError(
                f"Source entity {request.source_entity_id} is not active",
                details={
                    "source_entity_id": str(request.source_entity_id),
                    "status": source.status,
                },
                request_id=str(request.request_id),
            )
        effects = self.freeze_merge_effects(
            source_entity_id=source.id, target_entity_id=target.id
        )
        self.apply_frozen_merge(effects)
        merged = self._entities.get(source.id)
        assert merged is not None
        return MergeEntityResponse(
            source=self._to_entity_response(merged),
            target=self._to_entity_response(target),
            request_id=request.request_id,
        )

    def freeze_merge_effects(
        self, *, source_entity_id: uuid.UUID, target_entity_id: uuid.UUID
    ) -> dict[str, object]:
        """Determine the complete ADR-007 rewrite and alias transfer before READY."""
        from sqlalchemy import select

        from semantic_memory.models import Statement
        from semantic_memory.models.enums import StatementStatus

        source = self._entities.get(source_entity_id)
        if source is None:
            raise UnknownEntityError(
                f"Source entity {source_entity_id} was not found",
                details={"source_entity_id": str(source_entity_id)},
            )
        canonical_norm = normalize_text(source.canonical_name)
        alias_transfers: list[dict[str, str]] = [
            {
                "alias": source.canonical_name,
                "identity_strength": AliasIdentityStrength.AUTHORITATIVE.value,
            }
        ]
        for row in self._entities.list_alias_entries(source.id):
            if normalize_text(row.alias) == canonical_norm:
                continue
            alias_transfers.append(
                {"alias": row.alias, "identity_strength": row.identity_strength}
            )

        statement_rewrites: list[dict[str, object]] = []
        subject_rows = list(
            self._session.scalars(
                select(Statement).where(Statement.subject_entity_id == source_entity_id)
            ).all()
        )
        for statement in subject_rows:
            duplicate = self._session.scalar(
                select(Statement.id).where(
                    Statement.id != statement.id,
                    Statement.subject_entity_id == target_entity_id,
                    Statement.predicate_id == statement.predicate_id,
                    Statement.normalized_object == statement.normalized_object,
                    Statement.valid_from.is_not_distinct_from(statement.valid_from),
                    Statement.valid_to.is_not_distinct_from(statement.valid_to),
                    Statement.status == StatementStatus.ASSERTED.value,
                )
            )
            action = (
                "retract_duplicate"
                if duplicate is not None
                and statement.status == StatementStatus.ASSERTED.value
                else "rewrite_subject"
            )
            statement_rewrites.append(
                {
                    "statement_id": str(statement.id),
                    "action": action,
                    "previous_status": statement.status,
                    "previous_subject_entity_id": str(statement.subject_entity_id),
                    "previous_object_entity_id": None
                    if statement.object_entity_id is None
                    else str(statement.object_entity_id),
                    "duplicate_statement_id": None if duplicate is None else str(duplicate),
                }
            )
        object_rows = list(
            self._session.scalars(
                select(Statement).where(Statement.object_entity_id == source_entity_id)
            ).all()
        )
        rewritten_ids = {str(item["statement_id"]) for item in statement_rewrites}
        for statement in object_rows:
            if str(statement.id) in rewritten_ids:
                # Self-loop: subject rewrite already covers this row; object still needs rewrite
                # unless the row will be retracted as a subject duplicate.
                existing = next(
                    item
                    for item in statement_rewrites
                    if item["statement_id"] == str(statement.id)
                )
                if existing["action"] == "retract_duplicate":
                    continue
                existing["action"] = "rewrite_subject_and_object"
                continue
            duplicate = self._session.scalar(
                select(Statement.id).where(
                    Statement.id != statement.id,
                    Statement.object_entity_id == target_entity_id,
                    Statement.subject_entity_id == statement.subject_entity_id,
                    Statement.predicate_id == statement.predicate_id,
                    Statement.valid_from.is_not_distinct_from(statement.valid_from),
                    Statement.valid_to.is_not_distinct_from(statement.valid_to),
                    Statement.status == StatementStatus.ASSERTED.value,
                )
            )
            action = (
                "retract_duplicate"
                if duplicate is not None
                and statement.status == StatementStatus.ASSERTED.value
                else "rewrite_object"
            )
            statement_rewrites.append(
                {
                    "statement_id": str(statement.id),
                    "action": action,
                    "previous_status": statement.status,
                    "previous_subject_entity_id": str(statement.subject_entity_id),
                    "previous_object_entity_id": str(source_entity_id),
                    "duplicate_statement_id": None if duplicate is None else str(duplicate),
                }
            )
        return {
            "source_entity_id": str(source_entity_id),
            "target_entity_id": str(target_entity_id),
            "alias_transfers": alias_transfers,
            "statement_rewrites": statement_rewrites,
        }

    def apply_frozen_merge(self, payload: dict[str, object]) -> uuid.UUID:
        """Apply a frozen ADR-007 merge. Does not discover additional rewrites."""
        from semantic_memory.models.enums import StatementStatus

        source_id = uuid.UUID(str(payload["source_entity_id"]))
        target_id = uuid.UUID(str(payload["target_entity_id"]))
        source = self._entities.get(source_id, populate_existing=True)
        target = self._entities.get(target_id, populate_existing=True)
        if source is None or target is None:
            raise UnknownEntityError(
                "Merge entities missing at apply",
                details={
                    "source_entity_id": str(source_id),
                    "target_entity_id": str(target_id),
                },
            )
        blocked = self.unsupported_merge_references(source_id)
        learning = blocked.get("learning") or {}
        functional = blocked.get("functional") or {}
        if (
            blocked.get("time_event_association_count")
            or any(learning.values())  # type: ignore[union-attr]
            or any(functional.values())  # type: ignore[union-attr]
        ):
            raise ValidationFailedError(
                "Unsafe merge rejected: source has TimeEvent, Learning, "
                "or other functional references that will not be remapped",
                details=blocked,
            )
        self._entities.mark_merged(source, target_entity_id=target.id)
        for item in payload.get("alias_transfers") or []:
            alias = str(item["alias"])  # type: ignore[index]
            strength = str(item["identity_strength"])  # type: ignore[index]
            if self._entities.alias_exists_on_other_entity(alias=alias, entity_id=target.id):
                continue
            self._entities.ensure_alias(
                entity_id=target.id,
                alias=alias,
                identity_strength=strength,
            )
        for rewrite in payload.get("statement_rewrites") or []:
            statement_id = uuid.UUID(str(rewrite["statement_id"]))  # type: ignore[index]
            row = self._statements.get(statement_id)
            if row is None:
                raise ValidationFailedError(
                    "Frozen merge statement is missing",
                    details={"statement_id": str(statement_id)},
                )
            expected_status = str(rewrite.get("previous_status"))  # type: ignore[union-attr]
            if row.status != expected_status:
                raise ValidationFailedError(
                    "Frozen merge statement changed",
                    details={"statement_id": str(statement_id), "status": row.status},
                )
            action = str(rewrite["action"])  # type: ignore[index]
            if action == "retract_duplicate":
                row.status = StatementStatus.RETRACTED.value
                continue
            if action in {"rewrite_subject", "rewrite_subject_and_object"}:
                row.subject_entity_id = target.id
            if action in {"rewrite_object", "rewrite_subject_and_object"}:
                row.object_entity_id = target.id
                row.normalized_object = f"entity:{target.id}"
        self._session.flush()
        return target.id

    def unsupported_merge_references(self, entity_id: uuid.UUID) -> dict[str, object]:
        """References that v1 merge must not silently rewrite."""
        from sqlalchemy import func, select

        from semantic_memory.models.knowledge_ingestion import (
            KnowledgeCandidate,
            KnowledgeIngestion,
            KnowledgeIngestionEffect,
        )
        from semantic_memory.models.learning import LearningAssessment
        from semantic_memory.models.provenance import Source
        from semantic_memory.repositories.time_events import TimeEventRepository

        session = self._session
        learning = self._learning_dependency_counts(entity_id)
        assessment_count = session.scalar(
            select(func.count()).select_from(LearningAssessment).where(
                LearningAssessment.learner_entity_id == entity_id
            )
        ) or 0
        source_links = session.scalar(
            select(func.count()).select_from(Source).where(Source.entity_id == entity_id)
        ) or 0
        external_refs = len(self._entities.list_external_references(entity_id))
        ingest_docs = session.scalar(
            select(func.count()).select_from(KnowledgeIngestion).where(
                KnowledgeIngestion.document_entity_id == entity_id
            )
        ) or 0
        committed_entities = session.scalar(
            select(func.count()).select_from(KnowledgeCandidate).where(
                KnowledgeCandidate.committed_entity_id == entity_id
            )
        ) or 0
        effect_entities = session.scalar(
            select(func.count()).select_from(KnowledgeIngestionEffect).where(
                KnowledgeIngestionEffect.entity_id == entity_id
            )
        ) or 0
        return {
            "time_event_association_count": int(
                TimeEventRepository(session).count_for_entity(entity_id)
            ),
            "learning": learning,
            "functional": {
                "learning_assessment_learner": int(assessment_count),
                "source_entity_links": int(source_links),
                "external_references": int(external_refs),
                "knowledge_ingestion_document": int(ingest_docs),
                "knowledge_candidate_committed_entity": int(committed_entities),
                "knowledge_ingestion_effect_entity": int(effect_entities),
            },
        }

    def _learning_dependency_counts(self, entity_id) -> dict[str, int]:
        """Count Learning FK references that block unsafe entity merge."""
        from sqlalchemy import func, or_, select

        from semantic_memory.models.learning import (
            LearningEnrollment,
            LearningItem,
            LearningScope,
            LearningScopeNode,
        )

        session = self._session
        as_learner_item = session.scalar(
            select(func.count()).select_from(LearningItem).where(
                LearningItem.learner_entity_id == entity_id
            )
        ) or 0
        as_target_item = session.scalar(
            select(func.count()).select_from(LearningItem).where(
                LearningItem.target_entity_id == entity_id
            )
        ) or 0
        as_scope_target = session.scalar(
            select(func.count()).select_from(LearningScopeNode).where(
                LearningScopeNode.target_entity_id == entity_id
            )
        ) or 0
        as_curriculum = session.scalar(
            select(func.count()).select_from(LearningScope).where(
                LearningScope.curriculum_entity_id == entity_id
            )
        ) or 0
        as_enrollment_learner = session.scalar(
            select(func.count()).select_from(LearningEnrollment).where(
                LearningEnrollment.learner_entity_id == entity_id
            )
        ) or 0
        _ = or_  # reserved for future combined checks
        return {
            "learning_item_as_learner": int(as_learner_item),
            "learning_item_as_target": int(as_target_item),
            "learning_scope_node_target": int(as_scope_target),
            "learning_scope_curriculum": int(as_curriculum),
            "learning_enrollment_learner": int(as_enrollment_learner),
        }

    def _create_entity_body(
        self,
        *,
        request: CreateEntityRequest,
        actor_id: uuid.UUID,
    ) -> CreateEntityResponse:
        ontology_class = self._ontology.get_class_by_key(
            namespace_key=request.namespace_key,
            class_key=request.class_key,
        )
        if ontology_class is None:
            raise UnknownClassError(
                f"Unknown class '{request.namespace_key}:{request.class_key}'",
                details={
                    "namespace_key": request.namespace_key,
                    "class_key": request.class_key,
                },
                request_id=str(request.request_id),
            )

        external = request.external_reference
        # Provider adjudication runs before the advisory lock; deterministic
        # re-resolve + write happen under the lock (see IdentityService.resolve_for_create).
        resolution = self._identity.resolve_for_create(
            canonical_name=request.canonical_name,
            class_id=ontology_class.id,
            external_source_system=None if external is None else external.source_system,
            external_id=None if external is None else external.external_id,
            acquire_lock=lambda: self._entities.acquire_identity_lock(
                class_id=ontology_class.id,
                canonical_name=request.canonical_name,
            ),
        )

        return self._response_for_resolution(
            request,
            resolution,
            actor_id=actor_id,
            class_id=ontology_class.id,
        )

    def _response_for_resolution(
        self,
        request: CreateEntityRequest,
        resolution: ResolutionResult,
        *,
        actor_id: uuid.UUID,
        class_id: uuid.UUID,
    ) -> CreateEntityResponse:
        if resolution.outcome == ResolutionOutcome.AMBIGUOUS:
            return CreateEntityResponse(
                outcome=ResolutionOutcome.AMBIGUOUS,
                entity=None,
                candidates=resolution.candidates,
                request_id=request.request_id,
                reused=False,
                identity=resolution.identity,
            )

        if resolution.outcome == ResolutionOutcome.REUSE:
            assert resolution.entity is not None
            return CreateEntityResponse(
                outcome=ResolutionOutcome.REUSE,
                entity=self._to_entity_response(resolution.entity),
                candidates=[],
                request_id=request.request_id,
                reused=True,
                identity=resolution.identity,
            )

        entity = self._create_new_entity(
            request=request,
            actor_id=actor_id,
            class_id=class_id,
        )
        return CreateEntityResponse(
            outcome=ResolutionOutcome.CREATE,
            entity=self._to_entity_response(entity),
            candidates=[],
            request_id=request.request_id,
            reused=False,
            identity=resolution.identity,
        )

    def _create_new_entity(
        self,
        *,
        request: CreateEntityRequest,
        actor_id: uuid.UUID,
        class_id: uuid.UUID,
    ) -> Entity:
        for alias in request.aliases:
            matches = self._entities.find_by_alias(alias)
            if matches:
                raise DuplicateEntityError(
                    f"Alias '{alias}' already belongs to another entity",
                    details={
                        "alias": alias,
                        "entity_ids": [str(item.id) for item in matches],
                    },
                    request_id=str(request.request_id),
                )

        entity = self._entities.create(
            canonical_name=request.canonical_name.strip(),
            created_by_actor_id=actor_id,
        )
        self._entities.add_type(
            entity_id=entity.id,
            class_id=class_id,
            asserted_by_actor_id=actor_id,
        )

        self._entities.add_alias(
            entity_id=entity.id,
            alias=request.canonical_name,
            identity_strength=AliasIdentityStrength.SUPPORTING.value,
        )
        seen_normalized = {normalize_text(request.canonical_name)}
        for alias in request.aliases:
            normalized = normalize_text(alias)
            if not normalized or normalized in seen_normalized:
                continue
            self._entities.add_alias(
                entity_id=entity.id,
                alias=alias.strip(),
                identity_strength=AliasIdentityStrength.SUPPORTING.value,
            )
            seen_normalized.add(normalized)

        if request.external_reference is not None:
            ref = request.external_reference
            self._entities.add_external_reference(
                entity_id=entity.id,
                source_system=ref.source_system,
                external_id=ref.external_id,
                uri=ref.uri,
                label=ref.label,
            )
        return entity

    def _to_entity_response(self, entity: Entity) -> EntityResponse:
        types = [
            EntityTypeResponse(
                class_id=ontology_class.id,
                class_key=ontology_class.key,
                namespace_key=namespace_key,
            )
            for ontology_class, namespace_key in self._entities.list_types(entity.id)
        ]
        aliases = self._entities.list_aliases(entity.id)
        alias_entries = [
            EntityAliasEntry(
                alias=row.alias,
                identity_strength=AliasIdentityStrength(row.identity_strength),
            )
            for row in self._entities.list_alias_entries(entity.id)
        ]
        refs = [
            ExternalReferenceResponse(
                source_system=item.source_system,
                external_id=item.external_id,
                uri=item.uri,
                label=item.label,
            )
            for item in self._entities.list_external_references(entity.id)
        ]
        return EntityResponse(
            id=entity.id,
            canonical_name=entity.canonical_name,
            status=EntityStatus(entity.status),
            merged_into_entity_id=entity.merged_into_entity_id,
            types=types,
            aliases=aliases,
            alias_entries=alias_entries,
            external_references=refs,
            created_at=entity.created_at,
            updated_at=entity.updated_at,
        )
