"""Statement assertion, supersession, retraction, and timeline services."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy.orm import Session

from semantic_memory.exceptions import (
    AmbiguousEntityError,
    DomainViolationError,
    InvalidLiteralTypeError,
    InvalidStateTransitionError,
    RangeViolationError,
    SourceAuthorityDeniedError,
    SourceAuthorityRequiredError,
    SourcePermissionDeniedError,
    UnknownEntityError,
    UnknownPredicateError,
    UnknownStatementError,
    ValidationFailedError,
)
from semantic_memory.models import EntityStatus, Statement
from semantic_memory.models.capabilities import Capability
from semantic_memory.models.enums import Cardinality, StatementStatus, ValueKind
from semantic_memory.repositories.entities import EntityRepository
from semantic_memory.repositories.ontology import OntologyRepository
from semantic_memory.repositories.statements import StatementRepository
from semantic_memory.schemas.identity import IdentityResolutionResult
from semantic_memory.schemas.memory_quality import ChangeContext
from semantic_memory.schemas.statements import (
    AssertionOutcome,
    AssertStatementRequest,
    AssertStatementResponse,
    CorrectStatementRequest,
    RetractStatementRequest,
    RetractStatementResponse,
    StatementResponse,
    SupersedeStatementRequest,
    SupersedeStatementResponse,
    TimelineEntry,
    TimelineResponse,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.conflicts import ConflictService
from semantic_memory.services.entities import EntityService, WriteSideResolution
from semantic_memory.services.identity_write import (
    CLARIFY_MESSAGE,
    identity_clarify_details,
)
from semantic_memory.services.memory_quality import MemoryQualityService
from semantic_memory.services.mutation_projections import MutationProjectionMixin
from semantic_memory.services.mutations import MutationRunner
from semantic_memory.services.write_clarifications import WriteClarificationService
from semantic_memory.validation.literals import (
    normalize_confidence,
    normalize_object_identity,
    normalize_optional_to_utc,
    normalize_to_utc,
)


class _ClarifySides(Exception):
    """Abort the write savepoint when any side needs clarification."""

    def __init__(
        self,
        *,
        subject_identity: IdentityResolutionResult | None,
        object_identity: IdentityResolutionResult | None,
    ) -> None:
        super().__init__("identity clarification required")
        self.subject_identity = subject_identity
        self.object_identity = object_identity


class StatementService(MutationProjectionMixin):
    def __init__(self, session: Session) -> None:
        self._session = session
        self._actors = ActorService(session)
        self._entities = EntityRepository(session)
        self._entity_service = EntityService(session)
        self._ontology = OntologyRepository(session)
        self._statements = StatementRepository(session)
        self._mutations = MutationRunner(session)
        self._conflicts = ConflictService(session)
        self._write_clarifications = WriteClarificationService(session)
        self._memory_quality = MemoryQualityService(session)

    def get(self, statement_id: uuid.UUID) -> StatementResponse:
        statement = self._statements.get(statement_id)
        if statement is None:
            raise UnknownStatementError(
                f"Statement {statement_id} was not found",
                details={"statement_id": str(statement_id)},
            )
        return self.to_response(statement)

    def to_response(self, statement: Statement) -> StatementResponse:
        """Map an already-loaded ORM statement to the API DTO (no extra PK fetch)."""
        return self._to_response(statement)

    def assert_statement(
        self,
        request: AssertStatementRequest,
        *,
        force_create_sides: set[str] | None = None,
        issue_clarification: bool = True,
    ) -> AssertStatementResponse:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        sides = force_create_sides or set()
        result = self._mutations.run(
            actor=actor,
            operation_name="assert_statement",
            request=request,
            response_model=AssertStatementResponse,
            constraint_name="statement_write",
            execute=lambda: self._assert_new(
                request=request,
                actor_id=actor.id,
                force_create_sides=sides,
            ),
            post_execute=lambda response, operation_id: self._attach_quality_warnings_assert(
                response, actor_id=actor.id, operation_id=operation_id
            ),
        )
        if (
            issue_clarification
            and result.outcome == AssertionOutcome.CLARIFY
            and result.clarification_request_id is None
        ):
            clar = self._write_clarifications.issue_for_assert(
                request=request,
                result=result,
                actor_id=actor.id,
            )
            from semantic_memory.services.mutation_projections import build_clarification_action

            result = result.model_copy(
                update={
                    "clarification_request_id": clar.id,
                    "clarification": build_clarification_action(
                        subject_identity=result.subject_identity,
                        object_identity=result.object_identity,
                        clarification_request_id=clar.id,
                    ),
                }
            )
        return result

    def assert_statement_resumed(
        self,
        *,
        request: AssertStatementRequest,
        actor_id: uuid.UUID,
        force_create_sides: set[str] | None = None,
    ) -> AssertStatementResponse:
        """Resume a frozen assert after write clarification.

        Does not issue a clarification handle; the answer path owns supersede/issue.
        """
        del actor_id
        return self.assert_statement(
            request,
            force_create_sides=force_create_sides,
            issue_clarification=False,
        )

    def supersede_statement(self, request: SupersedeStatementRequest) -> SupersedeStatementResponse:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        return self._mutations.run(
            actor=actor,
            operation_name="supersede_statement",
            request=request,
            response_model=SupersedeStatementResponse,
            constraint_name="statement_supersede",
            execute=lambda: self._supersede_body(request=request, actor_id=actor.id),
            post_execute=lambda response, operation_id: self._attach_quality_warnings_supersede(
                response, actor_id=actor.id, operation_id=operation_id
            ),
        )

    def retract_statement(self, request: RetractStatementRequest) -> RetractStatementResponse:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        return self._mutations.run(
            actor=actor,
            operation_name="retract_statement",
            request=request,
            response_model=RetractStatementResponse,
            constraint_name="statement_retract",
            execute=lambda: self._retract_body(request=request),
            post_execute=lambda response, operation_id: self._attach_quality_warnings_retract(
                response, actor_id=actor.id, operation_id=operation_id
            ),
        )

    def correct_statement(self, request: CorrectStatementRequest) -> SupersedeStatementResponse:
        """Correct temporal bounds or object via supersession (immutable history)."""
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        supersede = self._correct_to_supersede(request)
        return self._mutations.run(
            actor=actor,
            operation_name="correct_statement",
            request=request,
            response_model=SupersedeStatementResponse,
            constraint_name="statement_correct",
            execute=lambda: self._supersede_body(request=supersede, actor_id=actor.id),
            post_execute=lambda response, operation_id: self._attach_quality_warnings_supersede(
                response, actor_id=actor.id, operation_id=operation_id
            ),
        )

    def get_timeline(self, entity_id: uuid.UUID) -> TimelineResponse:
        entity = self._entities.get(entity_id)
        if entity is None:
            raise UnknownEntityError(
                f"Entity {entity_id} was not found",
                details={"entity_id": str(entity_id)},
            )
        identity_ids = self._entities.identity_group_ids(entity_id)
        survivor_id = self._entities.resolve_survivor_id(entity_id)
        entries: list[TimelineEntry] = []
        for statement in self._statements.list_for_entity_timeline(identity_ids):
            response = self._to_response(statement)
            sort_time = response.valid_from or response.asserted_at
            entries.append(TimelineEntry(statement=response, sort_time=sort_time))
        return TimelineResponse(entity_id=survivor_id, entries=entries)

    def _supersede_body(
        self, *, request: SupersedeStatementRequest, actor_id: uuid.UUID
    ) -> SupersedeStatementResponse:
        previous = self._statements.get(request.previous_statement_id)
        if previous is None:
            raise UnknownStatementError(
                f"Statement {request.previous_statement_id} was not found",
                details={"statement_id": str(request.previous_statement_id)},
                request_id=str(request.request_id),
            )
        if previous.status != StatementStatus.ASSERTED.value:
            raise InvalidStateTransitionError(
                "Only asserted statements can be superseded",
                details={
                    "statement_id": str(previous.id),
                    "status": previous.status,
                },
                request_id=str(request.request_id),
            )
        self._reject_source_managed_ordinary_path(
            previous,
            request_id=str(request.request_id),
            operation="supersede",
        )

        assert_request = self._supersede_to_assert(request=request, previous=previous)

        # Clear the asserted slot before creating the replacement so cardinality-one
        # predicates can accept the new statement while history is preserved.
        previous.status = StatementStatus.SUPERSEDED.value
        self._session.flush()

        created = self._assert_new(request=assert_request, actor_id=actor_id)
        if created.outcome == AssertionOutcome.CLARIFY:
            raise AmbiguousEntityError(
                CLARIFY_MESSAGE,
                details=identity_clarify_details(
                    subject_identity=created.subject_identity,
                    object_identity=created.object_identity,
                ),
                request_id=str(request.request_id),
            )
        if created.statement is None or created.outcome not in {
            AssertionOutcome.CREATE,
            AssertionOutcome.REUSE,
        }:
            raise InvalidStateTransitionError(
                "Supersession requires a replacement statement (create or reuse)",
                details={
                    "previous_statement_id": str(previous.id),
                    "outcome": created.outcome.value if created.outcome else None,
                },
                request_id=str(request.request_id),
            )
        # REUSE is allowed when an equivalent asserted statement already exists
        # (e.g. correcting an undated duplicate onto a correctly bounded one).
        previous.superseded_by_statement_id = created.statement.id
        self._session.flush()
        raw = SupersedeStatementResponse(
            previous_statement=self._to_response(previous),
            statement=created.statement,
            request_id=request.request_id,
            reused=created.reused,
            conflict_ids=list(created.conflict_ids),
            subject_identity=created.subject_identity,
            object_identity=created.object_identity,
        )
        return self._project_supersede(raw, mode=request.return_mode, created=created)

    def _correct_to_supersede(self, request: CorrectStatementRequest) -> SupersedeStatementRequest:
        fields_set = request.model_fields_set
        payload: dict[str, object] = {
            "actor_key": request.actor_key,
            "request_id": request.request_id,
            "idempotency_key": request.idempotency_key,
            "trace_id": request.trace_id,
            "dry_run": request.dry_run,
            "return_mode": request.return_mode,
            "previous_statement_id": request.statement_id,
        }
        for name in (
            "object_entity_id",
            "object",
            "object_string",
            "object_number",
            "object_boolean",
            "object_datetime",
            "object_json",
            "observed_at",
            "valid_from",
            "valid_to",
            "confidence",
            "metadata",
        ):
            if name in fields_set:
                payload[name] = getattr(request, name)
        return SupersedeStatementRequest.model_validate(payload)

    def _supersede_to_assert(
        self, *, request: SupersedeStatementRequest, previous: Statement
    ) -> AssertStatementRequest:
        prev = self._to_response(previous)
        fields_set = request.model_fields_set

        if request.subject is not None:
            subject_entity_id = None
            subject = request.subject
        elif "subject_entity_id" in fields_set and request.subject_entity_id is not None:
            subject_entity_id = request.subject_entity_id
            subject = None
        else:
            subject_entity_id = previous.subject_entity_id
            subject = None

        predicate_key = (
            request.predicate_key if request.predicate_key is not None else prev.predicate_key
        )
        namespace_key = (
            request.namespace_key if request.namespace_key is not None else prev.namespace_key
        )

        object_keys = (
            "object_entity_id",
            "object",
            "object_string",
            "object_number",
            "object_boolean",
            "object_datetime",
            "object_json",
        )
        if any(name in fields_set for name in object_keys):
            object_fields = {name: getattr(request, name) for name in object_keys}
        else:
            object_fields = {
                "object_entity_id": prev.object_entity_id,
                "object": None,
                "object_string": prev.object_string,
                "object_number": prev.object_number,
                "object_boolean": prev.object_boolean,
                "object_datetime": prev.object_datetime,
                "object_json": prev.object_json,
            }

        def _pick[T](name: str, default: T) -> T:
            if name in fields_set:
                return getattr(request, name)  # type: ignore[no-any-return]
            return default

        metadata = _pick("metadata", dict(prev.metadata or {}))
        return AssertStatementRequest(
            actor_key=request.actor_key,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            trace_id=request.trace_id,
            dry_run=request.dry_run,
            subject_entity_id=subject_entity_id,
            subject=subject,
            predicate_key=predicate_key,
            namespace_key=namespace_key,
            observed_at=_pick("observed_at", prev.observed_at),
            valid_from=_pick("valid_from", prev.valid_from),
            valid_to=_pick("valid_to", prev.valid_to),
            confidence=_pick("confidence", prev.confidence),
            metadata=metadata if isinstance(metadata, dict) else {},
            **object_fields,
        )

    def _retract_body(self, *, request: RetractStatementRequest) -> RetractStatementResponse:
        statement = self._statements.get(request.statement_id)
        if statement is None:
            raise UnknownStatementError(
                f"Statement {request.statement_id} was not found",
                details={"statement_id": str(request.statement_id)},
                request_id=str(request.request_id),
            )
        if statement.status == StatementStatus.RETRACTED.value:
            raw = RetractStatementResponse(
                statement=self._to_response(statement),
                request_id=request.request_id,
                reason=request.reason,
            )
            return self._project_retract(raw, mode=request.return_mode)
        if statement.status != StatementStatus.ASSERTED.value:
            raise InvalidStateTransitionError(
                "Only asserted statements can be retracted",
                details={
                    "statement_id": str(statement.id),
                    "status": statement.status,
                },
                request_id=str(request.request_id),
            )
        self._reject_source_managed_ordinary_path(
            statement,
            request_id=str(request.request_id),
            operation="retract",
        )
        if request.reason:
            meta = dict(statement.metadata_json or {})
            meta["retract_reason"] = request.reason
            statement.metadata_json = meta
        self._statements.mark_retracted(statement)
        raw = RetractStatementResponse(
            statement=self._to_response(statement),
            request_id=request.request_id,
            reason=request.reason,
        )
        return self._project_retract(raw, mode=request.return_mode)

    def _assert_new(
        self,
        *,
        request: AssertStatementRequest,
        actor_id: uuid.UUID,
        force_create_sides: set[str] | None = None,
    ) -> AssertStatementResponse:
        request = self._normalize_request_datetimes(request)
        self._validate_interval(request)
        sides = force_create_sides or set()
        try:
            confidence = normalize_confidence(request.confidence)
        except ValueError as exc:
            raise ValidationFailedError(
                str(exc),
                details={"confidence": str(request.confidence)},
                request_id=str(request.request_id),
            ) from exc

        try:
            with self._session.begin_nested():
                subject_side = self._resolve_subject_side(
                    request=request,
                    actor_id=actor_id,
                    force_create="subject" in sides,
                )
                object_side = self._resolve_object_side(
                    request=request,
                    actor_id=actor_id,
                    force_create="object" in sides,
                )
                if subject_side.clarify or (object_side is not None and object_side.clarify):
                    raise _ClarifySides(
                        subject_identity=subject_side.identity,
                        object_identity=None if object_side is None else object_side.identity,
                    )

                assert subject_side.entity_id is not None
                object_entity_id = None if object_side is None else object_side.entity_id
                resolved = request.model_copy(
                    update={
                        "subject_entity_id": subject_side.entity_id,
                        "subject": None,
                        "object_entity_id": object_entity_id
                        if object_side is not None
                        else request.object_entity_id,
                        "object": None,
                    }
                )
                response = self._assert_resolved(
                    request=resolved,
                    actor_id=actor_id,
                    confidence=confidence,
                )
                with_identity = response.model_copy(
                    update={
                        "subject_identity": subject_side.identity,
                        "object_identity": None if object_side is None else object_side.identity,
                    }
                )
                return self._project_assert(with_identity, mode=request.return_mode)
        except _ClarifySides as clarify:
            clarify_response = AssertStatementResponse(
                outcome=AssertionOutcome.CLARIFY,
                statement=None,
                request_id=request.request_id,
                reused=False,
                subject_identity=clarify.subject_identity,
                object_identity=clarify.object_identity,
            )
            return self._project_assert(clarify_response, mode=request.return_mode)

    def _resolve_subject_side(
        self,
        *,
        request: AssertStatementRequest,
        actor_id: uuid.UUID,
        force_create: bool = False,
    ) -> WriteSideResolution:
        return self._entity_service.resolve_or_clarify_for_write(
            entity_id=request.subject_entity_id,
            entity_input=request.subject,
            actor_id=actor_id,
            request_id=request.request_id,
            side="subject",
            force_create=force_create,
        )

    def _resolve_object_side(
        self,
        *,
        request: AssertStatementRequest,
        actor_id: uuid.UUID,
        force_create: bool = False,
    ) -> WriteSideResolution | None:
        if request.object is None and request.object_entity_id is None:
            return None
        return self._entity_service.resolve_or_clarify_for_write(
            entity_id=request.object_entity_id,
            entity_input=request.object,
            actor_id=actor_id,
            request_id=request.request_id,
            side="object",
            force_create=force_create,
        )

    def _assert_resolved(
        self,
        *,
        request: AssertStatementRequest,
        actor_id: uuid.UUID,
        confidence: Decimal | None,
    ) -> AssertStatementResponse:
        assert request.subject_entity_id is not None
        subject = self._entities.get(request.subject_entity_id)
        if subject is None or subject.status != EntityStatus.ACTIVE.value:
            raise UnknownEntityError(
                f"Subject entity {request.subject_entity_id} was not found or is inactive",
                details={"subject_entity_id": str(request.subject_entity_id)},
                request_id=str(request.request_id),
            )

        predicate = self._ontology.get_predicate_by_key(
            namespace_key=request.namespace_key,
            predicate_key=request.predicate_key,
        )
        if predicate is None:
            raise UnknownPredicateError(
                f"Unknown predicate '{request.namespace_key}:{request.predicate_key}'",
                details={
                    "namespace_key": request.namespace_key,
                    "predicate_key": request.predicate_key,
                },
                request_id=str(request.request_id),
            )
        revision = self._ontology.get_current_predicate_revision(predicate)
        if revision is None:
            raise UnknownPredicateError(
                f"Predicate '{request.predicate_key}' has no current revision",
                details={"predicate_id": str(predicate.id)},
                request_id=str(request.request_id),
            )

        value_kind = ValueKind(revision.value_kind)
        self._validate_object_matches_kind(request, value_kind)
        self._validate_domain(request, revision.id, subject.id)
        if value_kind == ValueKind.ENTITY:
            self._validate_range(request, revision.id)

        try:
            normalized_object = normalize_object_identity(
                value_kind=value_kind,
                object_entity_id=request.object_entity_id,
                object_string=request.object_string,
                object_number=request.object_number,
                object_boolean=request.object_boolean,
                object_datetime=request.object_datetime,
                object_json=request.object_json,
            )
        except ValueError as exc:
            raise InvalidLiteralTypeError(
                str(exc),
                details={"value_kind": value_kind.value},
                request_id=str(request.request_id),
            ) from exc

        if revision.cardinality == Cardinality.ONE.value:
            self._statements.acquire_predicate_lock(
                subject_entity_id=subject.id,
                predicate_id=predicate.id,
            )
        else:
            self._statements.acquire_assertion_lock(
                subject_entity_id=subject.id,
                predicate_id=predicate.id,
                normalized_object=normalized_object,
                valid_from=request.valid_from,
                valid_to=request.valid_to,
            )

        existing = self._statements.find_semantic_duplicate(
            subject_entity_id=subject.id,
            predicate_id=predicate.id,
            normalized_object=normalized_object,
            valid_from=request.valid_from,
            valid_to=request.valid_to,
        )
        if existing is not None:
            return AssertStatementResponse(
                outcome=AssertionOutcome.REUSE,
                statement=self._to_response(existing),
                request_id=request.request_id,
                reused=True,
            )

        others: list[Statement] = []
        if revision.cardinality == Cardinality.ONE.value:
            others = self._statements.find_asserted_for_predicate(
                subject_entity_id=subject.id,
                predicate_id=predicate.id,
            )

        statement = self._statements.create(
            subject_entity_id=subject.id,
            predicate_id=predicate.id,
            actor_id=actor_id,
            asserted_at=datetime.now(UTC),
            normalized_object=normalized_object,
            object_entity_id=request.object_entity_id,
            object_string=request.object_string,
            object_number=request.object_number,
            object_boolean=request.object_boolean,
            object_datetime=request.object_datetime,
            object_json=request.object_json,
            observed_at=request.observed_at,
            valid_from=request.valid_from,
            valid_to=request.valid_to,
            confidence=confidence,
            metadata=request.metadata,
        )
        conflict_ids: list[uuid.UUID] = []
        if others:
            recorded = self._conflicts.record_cardinality_conflicts(
                new_statement=statement,
                existing=others,
                predicate_key=request.predicate_key,
            )
            conflict_ids = [item.id for item in recorded]
        return AssertStatementResponse(
            outcome=AssertionOutcome.CREATE,
            statement=self._to_response(statement),
            request_id=request.request_id,
            reused=False,
            conflict_ids=conflict_ids,
        )

    def _normalize_request_datetimes(
        self, request: AssertStatementRequest
    ) -> AssertStatementRequest:
        try:
            return request.model_copy(
                update={
                    "observed_at": normalize_optional_to_utc(request.observed_at),
                    "valid_from": normalize_optional_to_utc(request.valid_from),
                    "valid_to": normalize_optional_to_utc(request.valid_to),
                    "object_datetime": (
                        None
                        if request.object_datetime is None
                        else normalize_to_utc(request.object_datetime)
                    ),
                }
            )
        except ValueError as exc:
            raise ValidationFailedError(
                str(exc),
                details={"field": "datetime"},
                request_id=str(request.request_id),
            ) from exc

    def _validate_interval(self, request: AssertStatementRequest) -> None:
        if (
            request.valid_from is not None
            and request.valid_to is not None
            and request.valid_to < request.valid_from
        ):
            raise ValidationFailedError(
                "valid_to must be greater than or equal to valid_from",
                details={
                    "valid_from": request.valid_from.isoformat(),
                    "valid_to": request.valid_to.isoformat(),
                },
                request_id=str(request.request_id),
            )

    def _validate_object_matches_kind(
        self, request: AssertStatementRequest, value_kind: ValueKind
    ) -> None:
        mapping: dict[ValueKind, object] = {
            ValueKind.ENTITY: request.object_entity_id,
            ValueKind.STRING: request.object_string,
            ValueKind.NUMBER: request.object_number,
            ValueKind.BOOLEAN: request.object_boolean,
            ValueKind.DATETIME: request.object_datetime,
            ValueKind.JSON: request.object_json,
        }
        if mapping[value_kind] is None:
            raise InvalidLiteralTypeError(
                f"Predicate requires a {value_kind.value} object",
                details={"value_kind": value_kind.value},
                request_id=str(request.request_id),
            )

    def _validate_domain(
        self,
        request: AssertStatementRequest,
        predicate_revision_id: uuid.UUID,
        subject_entity_id: uuid.UUID,
    ) -> None:
        domain_ids = set(self._ontology.list_domain_class_ids(predicate_revision_id))
        if not domain_ids:
            return
        subject_types = [
            ontology_class.id
            for ontology_class, _ns in self._entities.list_types(subject_entity_id)
        ]
        if not subject_types:
            raise DomainViolationError(
                "Subject entity has no ontology types for domain validation",
                details={"subject_entity_id": str(subject_entity_id)},
                request_id=str(request.request_id),
            )
        if any(
            self._ontology.class_satisfies(class_id=class_id, allowed_class_ids=domain_ids)
            for class_id in subject_types
        ):
            return
        raise DomainViolationError(
            "Subject entity type is outside the predicate domain",
            details={
                "subject_entity_id": str(subject_entity_id),
                "predicate_key": request.predicate_key,
                "subject_class_ids": [str(item) for item in subject_types],
                "domain_class_ids": [str(item) for item in domain_ids],
            },
            request_id=str(request.request_id),
        )

    def _validate_range(
        self, request: AssertStatementRequest, predicate_revision_id: uuid.UUID
    ) -> None:
        assert request.object_entity_id is not None
        obj = self._entities.get(request.object_entity_id)
        if obj is None or obj.status != EntityStatus.ACTIVE.value:
            raise UnknownEntityError(
                f"Object entity {request.object_entity_id} was not found or is inactive",
                details={"object_entity_id": str(request.object_entity_id)},
                request_id=str(request.request_id),
            )
        range_ids = set(self._ontology.list_range_class_ids(predicate_revision_id))
        if not range_ids:
            return
        object_types = [
            ontology_class.id
            for ontology_class, _ns in self._entities.list_types(request.object_entity_id)
        ]
        if not object_types:
            raise RangeViolationError(
                "Object entity has no ontology types for range validation",
                details={"object_entity_id": str(request.object_entity_id)},
                request_id=str(request.request_id),
            )
        if any(
            self._ontology.class_satisfies(class_id=class_id, allowed_class_ids=range_ids)
            for class_id in object_types
        ):
            return
        raise RangeViolationError(
            "Object entity type is outside the predicate range",
            details={
                "object_entity_id": str(request.object_entity_id),
                "predicate_key": request.predicate_key,
                "object_class_ids": [str(item) for item in object_types],
                "range_class_ids": [str(item) for item in range_ids],
            },
            request_id=str(request.request_id),
        )

    def _reject_source_managed_ordinary_path(
        self,
        statement: Statement,
        *,
        request_id: str,
        operation: str,
    ) -> None:
        """Legacy supersede/retract must not bypass exclusive source ownership."""
        from semantic_memory.services.mutation_plan.source_authority import (
            require_source_managed_path,
        )

        check = require_source_managed_path(statement, source_id=None)
        if check.ok:
            return
        details = dict(check.details or {})
        details["operation"] = operation
        if check.error_code == "SOURCE_AUTHORITY_DENIED":
            raise SourceAuthorityDeniedError(
                check.message or "Source authority denied",
                details=details,
                request_id=request_id,
            )
        if check.error_code == "SOURCE_PERMISSION_DENIED":
            raise SourcePermissionDeniedError(
                check.message or "Source permission denied",
                details=details,
                request_id=request_id,
            )
        raise SourceAuthorityRequiredError(
            check.message
            or (
                f"Statement is exclusively source-managed; ordinary {operation} "
                "is not permitted"
            ),
            details=details,
            request_id=request_id,
        )

    def _to_response(self, statement: Statement) -> StatementResponse:
        predicate = self._ontology.get_predicate(statement.predicate_id)
        if predicate is None:
            raise UnknownPredicateError(
                f"Predicate {statement.predicate_id} was not found",
                details={"predicate_id": str(statement.predicate_id)},
            )
        namespace_key = self._ontology.get_namespace_key(predicate.namespace_id) or "unknown"
        return StatementResponse(
            id=statement.id,
            subject_entity_id=statement.subject_entity_id,
            predicate_id=statement.predicate_id,
            predicate_key=predicate.key,
            namespace_key=namespace_key,
            object_entity_id=statement.object_entity_id,
            object_string=statement.object_string,
            object_number=statement.object_number,
            object_boolean=statement.object_boolean,
            object_datetime=statement.object_datetime,
            object_json=statement.object_json,
            status=StatementStatus(statement.status),
            asserted_at=statement.asserted_at,
            observed_at=statement.observed_at,
            valid_from=statement.valid_from,
            valid_to=statement.valid_to,
            confidence=statement.confidence,
            actor_id=statement.actor_id,
            normalized_object=statement.normalized_object,
            superseded_by_statement_id=statement.superseded_by_statement_id,
            retracts_statement_id=statement.retracts_statement_id,
            created_at=statement.created_at,
            metadata=dict(statement.metadata_json or {}),
        )

    def _attach_quality_warnings_assert(
        self,
        result: AssertStatementResponse,
        *,
        actor_id: uuid.UUID,
        operation_id: uuid.UUID,
    ) -> AssertStatementResponse:
        if result.outcome == AssertionOutcome.CLARIFY or result.statement is None:
            return result
        ctx = ChangeContext(
            actor_id=actor_id,
            operation_id=operation_id,
            request_id=result.request_id,
            operation_name="assert_statement",
            dry_run=bool(result.dry_run),
            touched_entity_ids=[result.statement.subject_entity_id]
            + (
                [result.statement.object_entity_id]
                if result.statement.object_entity_id is not None
                else []
            ),
            touched_statement_ids=[result.statement.id],
            touched_predicate_ids=[result.statement.predicate_id],
        )
        warnings = self._memory_quality.inspect_after_write(ctx)
        if not warnings:
            return result
        return result.model_copy(update={"quality_warnings": warnings})

    def _attach_quality_warnings_supersede(
        self,
        result: SupersedeStatementResponse,
        *,
        actor_id: uuid.UUID,
        operation_id: uuid.UUID,
    ) -> SupersedeStatementResponse:
        touched_entities = [
            result.statement.subject_entity_id,
            result.previous_statement.subject_entity_id,
        ]
        if result.statement.object_entity_id is not None:
            touched_entities.append(result.statement.object_entity_id)
        if result.previous_statement.object_entity_id is not None:
            touched_entities.append(result.previous_statement.object_entity_id)
        ctx = ChangeContext(
            actor_id=actor_id,
            operation_id=operation_id,
            request_id=result.request_id,
            operation_name="supersede_statement",
            dry_run=bool(result.dry_run),
            touched_entity_ids=list(dict.fromkeys(touched_entities)),
            touched_statement_ids=[result.statement.id, result.previous_statement.id],
            touched_predicate_ids=[result.statement.predicate_id],
            supersession_edges=[(result.previous_statement.id, result.statement.id)],
        )
        warnings = self._memory_quality.inspect_after_write(ctx)
        if not warnings:
            return result
        return result.model_copy(update={"quality_warnings": warnings})

    def _attach_quality_warnings_retract(
        self,
        result: RetractStatementResponse,
        *,
        actor_id: uuid.UUID,
        operation_id: uuid.UUID,
    ) -> RetractStatementResponse:
        touched_entities = [result.statement.subject_entity_id]
        if result.statement.object_entity_id is not None:
            touched_entities.append(result.statement.object_entity_id)
        ctx = ChangeContext(
            actor_id=actor_id,
            operation_id=operation_id,
            request_id=result.request_id,
            operation_name="retract_statement",
            dry_run=bool(result.dry_run),
            touched_entity_ids=touched_entities,
            touched_statement_ids=[result.statement.id],
            touched_predicate_ids=[result.statement.predicate_id],
        )
        warnings = self._memory_quality.inspect_after_write(ctx)
        if not warnings:
            return result
        return result.model_copy(update={"quality_warnings": warnings})
