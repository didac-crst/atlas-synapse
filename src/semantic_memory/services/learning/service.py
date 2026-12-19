"""Learning domain service — prepare computes, commit applies."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from semantic_memory.exceptions import (
    IdempotencyKeyReusedError,
    ValidationFailedError,
)
from semantic_memory.models.capabilities import Capability
from semantic_memory.models.enums import CommitPolicy, ExecutionPlanStatus, PlanOpType
from semantic_memory.models.execution_plans import ExecutionPlan
from semantic_memory.models.learning import (
    LearningAssessmentResult,
    LearningItem,
    LearningScope,
    LearningScopeNode,
)
from semantic_memory.repositories.entities import EntityRepository
from semantic_memory.repositories.learning import LearningRepository
from semantic_memory.schemas.execution_plans import ExecutionPlanView, PlanAssumption, PlanOp
from semantic_memory.schemas.learning import (
    CloneLearningScopeRequest,
    CloseLearningEnrollmentRequest,
    CorrectLearningAssessmentResultRequest,
    CurriculumProgressView,
    EnrollLearningScopeRequest,
    GetLearningAssessmentRequest,
    GetLearningMasteryAsOfRequest,
    GetLearningScopeTreeRequest,
    LearningEnrollmentView,
    LearningItemView,
    LearningScopeNodeView,
    LearningScopeView,
    ListLearningAssessmentsRequest,
    ListLearningEnrollmentsRequest,
    ListLearningItemsRequest,
    ListLearningScopesRequest,
    MigrateLearningEnrollmentRequest,
    PublishLearningScopeRequest,
    RecordLearningAssessmentRequest,
    UpsertLearningItemRequest,
    UpsertLearningScopeNodeRequest,
    UpsertLearningScopeRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.learning.mastery import (
    DEFAULT_MASTERY_POLICY,
    EvidencePoint,
    recording_time_mastery_after,
    replay_mastery,
)
from semantic_memory.services.learning.mastery_shadow import (
    AUTHORITATIVE_POLICY,
    SHADOW_POLICY_IDS,
    SHADOW_POLICY_V0,
    estimate_shadow,
    evaluation_timestamp,
    resolve_shadow_policy,
    shadow_estimate_payload,
)
from semantic_memory.services.learning.progress import (
    AssessableNode,
    aggregate_duplicate_targets,
    assessment_coverage_ratio,
    average_assessed_mastery,
    completion_ratio,
    curriculum_ready,
    demonstrated_mastery_ratio,
    readiness,
)
from semantic_memory.services.mutation_plan import MutationPlanService
from semantic_memory.services.mutation_plan.assumptions import (
    entity_active_assumption,
    learning_item_unchanged_assumption,
    learning_result_unsuperseded_assumption,
    learning_scope_unchanged_assumption,
)
from semantic_memory.services.mutation_plan.authorization import require_learner_access


class LearningService:
    def __init__(self, session: Session) -> None:
        self._session = session
        self._actors = ActorService(session)
        self._repo = LearningRepository(session)
        self._entities = EntityRepository(session)
        self._plans = MutationPlanService(session)

    # --- authoring ---

    def create_scope(self, request: UpsertLearningScopeRequest) -> LearningScopeView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        replay = self._replay_committed(request, op="create_learning_scope")
        if replay is not None:
            return self._scope_view(self._repo.get_scope(replay.client_id_map["scope"]))  # type: ignore[arg-type]
        self._require_entity(request.curriculum_entity_id)
        scope_id = request.scope_id or uuid.uuid4()
        existing = self._repo.get_scope_by_curriculum_version(
            request.curriculum_entity_id, request.version
        )
        if existing is not None and (request.scope_id is None or existing.id != scope_id):
            raise ValidationFailedError(
                "Curriculum version already exists",
                details={
                    "curriculum_entity_id": str(request.curriculum_entity_id),
                    "version": request.version,
                    "scope_id": str(existing.id),
                },
            )
        if request.scope_id is not None:
            row = self._repo.get_scope(request.scope_id)
            if row is not None and row.publication_status != "draft":
                raise ValidationFailedError(
                    "Published scopes are immutable",
                    details={"scope_id": str(request.scope_id)},
                )
        assumptions = [entity_active_assumption(request.curriculum_entity_id)]
        actions = [
            {
                "type": "upsert_scope",
                "row": {
                    "id": str(scope_id),
                    "curriculum_entity_id": str(request.curriculum_entity_id),
                    "version": request.version,
                    "publication_status": "draft",
                    "readiness_policy_version": request.readiness_policy_version,
                    "curriculum_coverage": request.curriculum_coverage,
                    "duplicate_weight_mode": "sum",
                },
            }
        ]
        self._submit(
            actor_key=request.actor_key,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            trace_id=request.trace_id,
            actions=actions,
            assumptions=assumptions,
            client_id_map={"scope": scope_id},
            intent={"op": "create_learning_scope", "scope_id": str(scope_id)},
            request=request,
        )
        return self._scope_view(self._repo.get_scope(scope_id))  # type: ignore[arg-type]

    def upsert_node(self, request: UpsertLearningScopeNodeRequest) -> LearningScopeNodeView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        replay = self._replay_committed(request, op="upsert_learning_scope_node")
        if replay is not None:
            return self._node_view(self._repo.get_node(replay.client_id_map["node"]))  # type: ignore[arg-type]
        scope = self._repo.lock_scope(request.scope_id)
        if scope is None:
            raise ValidationFailedError(
                "Unknown learning scope", details={"scope_id": str(request.scope_id)}
            )
        if scope.publication_status != "draft":
            raise ValidationFailedError(
                "Cannot edit published scope",
                details={"scope_id": str(request.scope_id)},
            )
        if request.node_type == "target":
            if request.target_entity_id is None:
                raise ValidationFailedError(
                    "Target nodes require target_entity_id",
                    details={},
                )
            self._require_entity(request.target_entity_id)
        elif request.target_entity_id is not None:
            raise ValidationFailedError(
                "Group nodes must not set target_entity_id", details={}
            )
        if request.parent_node_id is not None:
            parent = self._repo.get_node(request.parent_node_id)
            if parent is None or parent.scope_id != request.scope_id:
                raise ValidationFailedError(
                    "Parent must belong to the same scope",
                    details={"parent_node_id": str(request.parent_node_id)},
                )
        node_id = request.node_id or uuid.uuid4()
        nodes = self._repo.list_nodes(request.scope_id)
        proposed_parent = request.parent_node_id
        if self._would_cycle(nodes, node_id=node_id, parent_node_id=proposed_parent):
            raise ValidationFailedError(
                "Parent change would create a cycle",
                details={"node_id": str(node_id)},
            )
        assumptions = [
            learning_scope_unchanged_assumption(scope.id, updated_at=scope.updated_at)
        ]
        if request.target_entity_id is not None:
            assumptions.append(entity_active_assumption(request.target_entity_id))
        actions = [
            {
                "type": "upsert_node",
                "row": {
                    "id": str(node_id),
                    "scope_id": str(request.scope_id),
                    "parent_node_id": (
                        None
                        if request.parent_node_id is None
                        else str(request.parent_node_id)
                    ),
                    "target_entity_id": (
                        None
                        if request.target_entity_id is None
                        else str(request.target_entity_id)
                    ),
                    "label": request.label,
                    "node_type": request.node_type,
                    "sort_order": request.sort_order,
                    "weight": None if request.weight is None else str(request.weight),
                    "required_mastery": (
                        None
                        if request.required_mastery is None
                        else str(request.required_mastery)
                    ),
                    "mandatory": request.mandatory,
                    "required_assessment_level": request.required_assessment_level,
                },
            }
        ]
        self._submit(
            actor_key=request.actor_key,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            trace_id=request.trace_id,
            actions=actions,
            assumptions=assumptions,
            client_id_map={"node": node_id},
            intent={"op": "upsert_learning_scope_node", "node_id": str(node_id)},
            request=request,
        )
        return self._node_view(self._repo.get_node(node_id))  # type: ignore[arg-type]

    def publish_scope(self, request: PublishLearningScopeRequest) -> LearningScopeView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        replay = self._replay_committed(request, op="publish_learning_scope")
        if replay is not None:
            return self._scope_view(self._repo.get_scope(replay.client_id_map["scope"]))  # type: ignore[arg-type]
        scope = self._repo.lock_scope(request.scope_id)
        if scope is None:
            raise ValidationFailedError(
                "Unknown learning scope", details={"scope_id": str(request.scope_id)}
            )
        if scope.publication_status == "published":
            return self._scope_view(scope)
        if scope.publication_status != "draft":
            raise ValidationFailedError(
                "Only draft scopes can be published",
                details={"status": scope.publication_status},
            )
        nodes = self._repo.list_nodes(scope.id)
        self._validate_publish_tree(nodes)
        published_at = datetime.now(UTC)
        assumptions = [
            learning_scope_unchanged_assumption(scope.id, updated_at=scope.updated_at)
        ]
        actions = [
            {
                "type": "publish_scope",
                "scope_id": str(scope.id),
                "published_at": published_at.isoformat(),
            }
        ]
        self._submit(
            actor_key=request.actor_key,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            trace_id=request.trace_id,
            actions=actions,
            assumptions=assumptions,
            client_id_map={"scope": scope.id},
            intent={"op": "publish_learning_scope", "scope_id": str(scope.id)},
            request=request,
        )
        return self._scope_view(self._repo.get_scope(scope.id))  # type: ignore[arg-type]

    def clone_scope(self, request: CloneLearningScopeRequest) -> LearningScopeView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        replay = self._replay_committed(request, op="clone_learning_scope")
        if replay is not None:
            return self._scope_view(self._repo.get_scope(replay.client_id_map["scope"]))  # type: ignore[arg-type]
        source = self._repo.get_scope(request.source_scope_id)
        if source is None:
            raise ValidationFailedError(
                "Unknown source scope",
                details={"source_scope_id": str(request.source_scope_id)},
            )
        if self._repo.get_scope_by_curriculum_version(
            source.curriculum_entity_id, request.new_version
        ):
            raise ValidationFailedError(
                "Target curriculum version already exists",
                details={"version": request.new_version},
            )
        new_scope_id = uuid.uuid4()
        nodes = self._topo_nodes(self._repo.list_nodes(source.id))
        id_map = {node.id: uuid.uuid4() for node in nodes}
        actions: list[dict[str, Any]] = [
            {
                "type": "upsert_scope",
                "row": {
                    "id": str(new_scope_id),
                    "curriculum_entity_id": str(source.curriculum_entity_id),
                    "version": request.new_version,
                    "publication_status": "draft",
                    "readiness_policy_version": source.readiness_policy_version,
                    "curriculum_coverage": source.curriculum_coverage,
                    "duplicate_weight_mode": source.duplicate_weight_mode,
                },
            }
        ]
        for node in nodes:
            actions.append(
                {
                    "type": "upsert_node",
                    "row": {
                        "id": str(id_map[node.id]),
                        "scope_id": str(new_scope_id),
                        "parent_node_id": (
                            None
                            if node.parent_node_id is None
                            else str(id_map[node.parent_node_id])
                        ),
                        "target_entity_id": (
                            None
                            if node.target_entity_id is None
                            else str(node.target_entity_id)
                        ),
                        "label": node.label,
                        "node_type": node.node_type,
                        "sort_order": node.sort_order,
                        "weight": None if node.weight is None else str(node.weight),
                        "required_mastery": (
                            None
                            if node.required_mastery is None
                            else str(node.required_mastery)
                        ),
                        "mandatory": node.mandatory,
                        "required_assessment_level": node.required_assessment_level,
                    },
                }
            )
        assumptions = [entity_active_assumption(source.curriculum_entity_id)]
        self._submit(
            actor_key=request.actor_key,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            trace_id=request.trace_id,
            actions=actions,
            assumptions=assumptions,
            client_id_map={"scope": new_scope_id},
            intent={
                "op": "clone_learning_scope",
                "source_scope_id": str(source.id),
                "new_scope_id": str(new_scope_id),
            },
            request=request,
        )
        return self._scope_view(self._repo.get_scope(new_scope_id))  # type: ignore[arg-type]

    # --- enrollment / items ---

    def enroll(self, request: EnrollLearningScopeRequest) -> LearningEnrollmentView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        self._require_learner_access(actor, request.learner_entity_id)
        replay = self._replay_committed(request, op="enroll_learning_scope")
        if replay is not None:
            return self._enrollment_view(
                self._repo.get_enrollment(replay.client_id_map["enrollment"])  # type: ignore[arg-type]
            )
        self._require_entity(request.learner_entity_id)
        scope = self._repo.get_scope(request.scope_id)
        if scope is None:
            raise ValidationFailedError(
                "Unknown learning scope", details={"scope_id": str(request.scope_id)}
            )
        if scope.publication_status != "published":
            raise ValidationFailedError(
                "Can only enroll in published scopes",
                details={"publication_status": scope.publication_status},
            )
        existing = self._repo.get_enrollment_for_scope(
            learner_entity_id=request.learner_entity_id, scope_id=scope.id
        )
        if existing is not None:
            return self._enrollment_view(existing)
        active = self._repo.find_active_enrollment_for_curriculum(
            learner_entity_id=request.learner_entity_id,
            curriculum_entity_id=scope.curriculum_entity_id,
        )
        if active is not None:
            raise ValidationFailedError(
                "Learner already has an active enrollment for this curriculum",
                details={
                    "enrollment_id": str(active.id),
                    "scope_id": str(active.scope_id),
                },
            )
        enrollment_id = uuid.uuid4()
        policy = request.readiness_policy_version or scope.readiness_policy_version
        started = datetime.now(UTC)
        actions = [
            {
                "type": "upsert_enrollment",
                "row": {
                    "id": str(enrollment_id),
                    "learner_entity_id": str(request.learner_entity_id),
                    "scope_id": str(scope.id),
                    "status": "active",
                    "priority": request.priority,
                    "readiness_policy_version": policy,
                    "started_at": started.isoformat(),
                },
            }
        ]
        assumptions = [
            entity_active_assumption(request.learner_entity_id),
            entity_active_assumption(scope.curriculum_entity_id),
        ]
        self._submit(
            actor_key=request.actor_key,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            trace_id=request.trace_id,
            actions=actions,
            assumptions=assumptions,
            client_id_map={"enrollment": enrollment_id},
            intent={"op": "enroll_learning_scope", "enrollment_id": str(enrollment_id)},
            request=request,
        )
        return self._enrollment_view(self._repo.get_enrollment(enrollment_id))  # type: ignore[arg-type]

    def close_enrollment(
        self, request: CloseLearningEnrollmentRequest
    ) -> LearningEnrollmentView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        enrollment = self._repo.get_enrollment(request.enrollment_id)
        if enrollment is None:
            raise ValidationFailedError(
                "Unknown enrollment",
                details={"enrollment_id": str(request.enrollment_id)},
            )
        self._require_learner_access(actor, enrollment.learner_entity_id)
        replay = self._replay_committed(request, op="close_learning_enrollment")
        if replay is not None:
            return self._enrollment_view(
                self._repo.get_enrollment(replay.client_id_map["enrollment"])  # type: ignore[arg-type]
            )
        if enrollment.status != "active" and request.status != "paused":
            # Allow abandon/complete from paused; block double-close of terminal.
            if enrollment.status in {"completed", "abandoned"}:
                return self._enrollment_view(enrollment)
        now = datetime.now(UTC)
        actions = [
            {
                "type": "close_enrollment",
                "enrollment_id": str(enrollment.id),
                "status": request.status,
                "completed_at": (
                    now.isoformat()
                    if request.status in {"completed", "abandoned"}
                    else None
                ),
            }
        ]
        self._submit(
            actor_key=request.actor_key,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            trace_id=request.trace_id,
            actions=actions,
            assumptions=[entity_active_assumption(enrollment.learner_entity_id)],
            client_id_map={"enrollment": enrollment.id},
            intent={
                "op": "close_learning_enrollment",
                "enrollment_id": str(enrollment.id),
                "status": request.status,
            },
            request=request,
        )
        return self._enrollment_view(self._repo.get_enrollment(enrollment.id))  # type: ignore[arg-type]

    def migrate_enrollment(
        self, request: MigrateLearningEnrollmentRequest
    ) -> LearningEnrollmentView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        prior = self._repo.get_enrollment(request.enrollment_id)
        if prior is None:
            raise ValidationFailedError(
                "Unknown enrollment",
                details={"enrollment_id": str(request.enrollment_id)},
            )
        self._require_learner_access(actor, prior.learner_entity_id)
        replay = self._replay_committed(request, op="migrate_learning_enrollment")
        if replay is not None:
            return self._enrollment_view(
                self._repo.get_enrollment(replay.client_id_map["enrollment"])  # type: ignore[arg-type]
            )
        new_scope = self._repo.get_scope(request.new_scope_id)
        if new_scope is None or new_scope.publication_status != "published":
            raise ValidationFailedError(
                "Migration target must be a published scope",
                details={"new_scope_id": str(request.new_scope_id)},
            )
        old_scope = self._repo.get_scope(prior.scope_id)
        if old_scope is None:
            raise ValidationFailedError("Prior scope missing", details={})
        if old_scope.curriculum_entity_id != new_scope.curriculum_entity_id:
            raise ValidationFailedError(
                "Migration must stay within the same curriculum",
                details={},
            )
        if prior.scope_id == new_scope.id:
            raise ValidationFailedError("Already on target scope", details={})
        existing_new = self._repo.get_enrollment_for_scope(
            learner_entity_id=prior.learner_entity_id, scope_id=new_scope.id
        )
        if existing_new is not None:
            raise ValidationFailedError(
                "Enrollment for target scope version already exists",
                details={"enrollment_id": str(existing_new.id)},
            )
        new_id = uuid.uuid4()
        now = datetime.now(UTC)
        actions = [
            {
                "type": "close_enrollment",
                "enrollment_id": str(prior.id),
                "status": request.close_status,
                "completed_at": now.isoformat(),
            },
            {
                "type": "upsert_enrollment",
                "row": {
                    "id": str(new_id),
                    "learner_entity_id": str(prior.learner_entity_id),
                    "scope_id": str(new_scope.id),
                    "status": "active",
                    "priority": prior.priority,
                    "readiness_policy_version": new_scope.readiness_policy_version,
                    "started_at": now.isoformat(),
                },
            },
        ]
        assumptions = [entity_active_assumption(prior.learner_entity_id)]
        self._submit(
            actor_key=request.actor_key,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            trace_id=request.trace_id,
            actions=actions,
            assumptions=assumptions,
            client_id_map={"enrollment": new_id},
            intent={
                "op": "migrate_learning_enrollment",
                "prior_enrollment_id": str(prior.id),
                "new_enrollment_id": str(new_id),
            },
            request=request,
        )
        return self._enrollment_view(self._repo.get_enrollment(new_id))  # type: ignore[arg-type]

    def upsert_item(self, request: UpsertLearningItemRequest) -> LearningItemView:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        self._require_learner_access(actor, request.learner_entity_id)
        replay = self._replay_committed(request, op="upsert_learning_item")
        if replay is not None:
            return self._item_view(self._repo.get_item(replay.client_id_map["item"]))  # type: ignore[arg-type]
        self._require_entity(request.learner_entity_id)
        self._require_entity(request.target_entity_id)
        existing = self._repo.get_item_for_target(
            learner_entity_id=request.learner_entity_id,
            target_entity_id=request.target_entity_id,
        )
        item_id = existing.id if existing is not None else uuid.uuid4()
        assumptions = [
            entity_active_assumption(request.learner_entity_id),
            entity_active_assumption(request.target_entity_id),
        ]
        if existing is not None:
            assumptions.append(
                learning_item_unchanged_assumption(
                    existing.id, updated_at=existing.updated_at
                )
            )
        actions = [
            {
                "type": "upsert_item",
                "row": {
                    "id": str(item_id),
                    "learner_entity_id": str(request.learner_entity_id),
                    "target_entity_id": str(request.target_entity_id),
                    "status": "active",
                    "priority": request.priority,
                    "mastery_policy_version": request.mastery_policy_version,
                    "next_review_at": (
                        None
                        if request.next_review_at is None
                        else request.next_review_at.isoformat()
                    ),
                },
            }
        ]
        self._submit(
            actor_key=request.actor_key,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            trace_id=request.trace_id,
            actions=actions,
            assumptions=assumptions,
            client_id_map={"item": item_id},
            intent={"op": "upsert_learning_item", "learning_item_id": str(item_id)},
            request=request,
        )
        return self._item_view(self._repo.get_item(item_id))  # type: ignore[arg-type]

    # --- assessments ---

    def record_assessment(
        self, request: RecordLearningAssessmentRequest
    ) -> dict[str, Any]:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        self._require_learner_access(actor, request.learner_entity_id)
        replay = self._replay_committed(request, op="record_learning_assessment")
        if replay is not None:
            result_ids = [
                str(replay.client_id_map[key])
                for key in sorted(replay.client_id_map)
                if key.startswith("result-")
            ]
            return {
                "assessment_id": str(replay.client_id_map["assessment"]),
                "result_ids": result_ids,
            }
        self._require_entity(request.learner_entity_id)
        evaluator = actor
        if request.evaluator_actor_key:
            evaluator = self._actors.require_active_actor(request.evaluator_actor_key)
        recorded_at = datetime.now(UTC)
        assessment_id = uuid.uuid4()
        actions: list[dict[str, Any]] = [
            {
                "type": "insert_assessment",
                "row": {
                    "id": str(assessment_id),
                    "learner_entity_id": str(request.learner_entity_id),
                    "evaluator_actor_id": str(evaluator.id),
                    "recorded_by_actor_id": str(actor.id),
                    "assessed_at": request.assessed_at.isoformat(),
                    "recorded_at": recorded_at.isoformat(),
                    "assessment_method": request.assessment_method,
                    "evidence": request.evidence,
                    "evaluation_policy_version": request.evaluation_policy_version,
                },
            }
        ]
        assumptions: list[PlanAssumption] = [
            entity_active_assumption(request.learner_entity_id)
        ]
        result_ids: list[uuid.UUID] = []
        for result_in in request.results:
            self._require_entity(result_in.target_entity_id)
            item = self._repo.get_item_for_target(
                learner_entity_id=request.learner_entity_id,
                target_entity_id=result_in.target_entity_id,
            )
            if item is None:
                item_id = uuid.uuid4()
                mastery_policy_version = DEFAULT_MASTERY_POLICY
                actions.append(
                    {
                        "type": "upsert_item",
                        "row": {
                            "id": str(item_id),
                            "learner_entity_id": str(request.learner_entity_id),
                            "target_entity_id": str(result_in.target_entity_id),
                            "status": "active",
                            "mastery_policy_version": mastery_policy_version,
                        },
                    }
                )
                # Synthetic item for replay prior = empty
                prior_points: list[EvidencePoint] = []
                item_updated_at = None
                learning_item_id = item_id
            else:
                prior_points = self._repo.evidence_points_for_item(item.id)
                mastery_policy_version = item.mastery_policy_version
                assumptions.append(
                    learning_item_unchanged_assumption(
                        item.id, updated_at=item.updated_at
                    )
                )
                item_updated_at = item.updated_at
                learning_item_id = item.id

            result_id = uuid.uuid4()
            result_ids.append(result_id)
            mastery_after = None
            if result_in.score is not None:
                mastery_after = recording_time_mastery_after(
                    prior_points, result_in.score
                )
            new_point = EvidencePoint(
                result_id=result_id,
                assessment_id=assessment_id,
                assessed_at=request.assessed_at,
                recorded_at=recorded_at,
                score=result_in.score,
            )
            retrospective = replay_mastery([*prior_points, new_point])
            actions.append(
                {
                    "type": "insert_result",
                    "row": {
                        "id": str(result_id),
                        "assessment_id": str(assessment_id),
                        "learning_item_id": str(learning_item_id),
                        "score": None if result_in.score is None else str(result_in.score),
                        "difficulty": result_in.difficulty,
                        "competence_level": result_in.competence_level,
                        "mastery_after": (
                            None if mastery_after is None else str(mastery_after)
                        ),
                        "feedback": result_in.feedback,
                        "evidence": result_in.evidence,
                        "mastery_policy_version": mastery_policy_version,
                        "mastery_policy_provenance": "captured",
                    },
                }
            )
            actions.append(
                {
                    "type": "set_item_mastery",
                    "learning_item_id": str(learning_item_id),
                    "current_mastery": (
                        None if retrospective is None else str(retrospective)
                    ),
                    "last_assessed_at": request.assessed_at.isoformat(),
                    "expected_updated_at": (
                        None if item_updated_at is None else item_updated_at.isoformat()
                    ),
                }
            )
            assumptions.append(entity_active_assumption(result_in.target_entity_id))

        self._submit(
            actor_key=request.actor_key,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            trace_id=request.trace_id,
            actions=actions,
            assumptions=assumptions,
            client_id_map={
                "assessment": assessment_id,
                **{f"result-{i}": rid for i, rid in enumerate(result_ids)},
            },
            intent={
                "op": "record_learning_assessment",
                "assessment_id": str(assessment_id),
            },
            request=request,
        )
        return {
            "assessment_id": str(assessment_id),
            "result_ids": [str(rid) for rid in result_ids],
        }

    def correct_result(
        self, request: CorrectLearningAssessmentResultRequest
    ) -> dict[str, Any]:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        prior = self._repo.get_result(request.supersedes_result_id)
        if prior is None:
            raise ValidationFailedError(
                "Unknown assessment result",
                details={"result_id": str(request.supersedes_result_id)},
            )
        assessment = self._repo.get_assessment(prior.assessment_id)
        if assessment is None:
            raise ValidationFailedError("Assessment missing", details={})
        self._require_learner_access(actor, assessment.learner_entity_id)
        replay = self._replay_committed(request, op="correct_learning_assessment_result")
        if replay is not None:
            return {
                "result_id": str(replay.client_id_map["result"]),
                "assessment_id": str(replay.client_id_map["assessment"]),
            }
        if self._repo.successor_for(prior.id) is not None:
            raise ValidationFailedError(
                "Result already has a correction successor",
                details={"result_id": str(prior.id)},
            )
        item = self._repo.get_item(prior.learning_item_id)
        if item is None:
            raise ValidationFailedError("Learning item missing", details={})
        assessed_at = request.assessed_at or assessment.assessed_at
        recorded_at = datetime.now(UTC)
        correction_assessment_id = uuid.uuid4()
        result_id = uuid.uuid4()
        prior_points = self._repo.evidence_points_for_item(item.id)
        new_point = EvidencePoint(
            result_id=result_id,
            assessment_id=correction_assessment_id,
            assessed_at=assessed_at,
            recorded_at=recorded_at,
            score=request.score if request.score is not None else prior.score,
            supersedes_result_id=prior.id,
        )
        known_then = [*prior_points, new_point]
        score = new_point.score
        mastery_after = replay_mastery(known_then) if score is not None else None
        retrospective = replay_mastery(known_then)
        actions = [
            {
                "type": "insert_assessment",
                "row": {
                    "id": str(correction_assessment_id),
                    "learner_entity_id": str(assessment.learner_entity_id),
                    "evaluator_actor_id": str(actor.id),
                    "recorded_by_actor_id": str(actor.id),
                    "assessed_at": assessed_at.isoformat(),
                    "recorded_at": recorded_at.isoformat(),
                    "assessment_method": "correction",
                    "evidence": request.evidence,
                    "evaluation_policy_version": assessment.evaluation_policy_version,
                },
            },
            {
                "type": "insert_result",
                "row": {
                    "id": str(result_id),
                    "assessment_id": str(correction_assessment_id),
                    "learning_item_id": str(item.id),
                    "score": None if score is None else str(score),
                    "mastery_after": (
                        None if mastery_after is None else str(mastery_after)
                    ),
                    "feedback": request.feedback,
                    "evidence": request.evidence,
                    "supersedes_result_id": str(prior.id),
                    "mastery_policy_version": item.mastery_policy_version,
                    "mastery_policy_provenance": "captured",
                },
            },
            {
                "type": "set_item_mastery",
                "learning_item_id": str(item.id),
                "current_mastery": (
                    None if retrospective is None else str(retrospective)
                ),
                "last_assessed_at": assessed_at.isoformat(),
            },
        ]
        assumptions = [
            learning_item_unchanged_assumption(item.id, updated_at=item.updated_at),
            learning_result_unsuperseded_assumption(prior.id),
            entity_active_assumption(assessment.learner_entity_id),
        ]
        self._submit(
            actor_key=request.actor_key,
            request_id=request.request_id,
            idempotency_key=request.idempotency_key,
            trace_id=request.trace_id,
            actions=actions,
            assumptions=assumptions,
            client_id_map={"result": result_id, "assessment": correction_assessment_id},
            intent={
                "op": "correct_learning_assessment_result",
                "supersedes_result_id": str(prior.id),
                "result_id": str(result_id),
            },
            request=request,
        )
        return {"result_id": str(result_id), "assessment_id": str(correction_assessment_id)}

    # --- reads ---

    def list_scopes(self, request: ListLearningScopesRequest) -> list[LearningScopeView]:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_READ)
        return [
            self._scope_view(row)
            for row in self._repo.list_scopes(
                curriculum_entity_id=request.curriculum_entity_id
            )
        ]

    def get_scope_tree(self, request: GetLearningScopeTreeRequest) -> dict[str, Any]:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_READ)
        scope = self._repo.get_scope(request.scope_id)
        if scope is None:
            raise ValidationFailedError(
                "Unknown learning scope", details={"scope_id": str(request.scope_id)}
            )
        nodes = self._repo.list_nodes(scope.id)
        return {
            "scope": self._scope_view(scope).model_dump(mode="json"),
            "nodes": [self._node_view(n).model_dump(mode="json") for n in nodes],
        }

    def list_enrollments(
        self, request: ListLearningEnrollmentsRequest
    ) -> list[LearningEnrollmentView]:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_READ)
        self._require_learner_access(actor, request.learner_entity_id)
        return [
            self._enrollment_view(row)
            for row in self._repo.list_enrollments(
                learner_entity_id=request.learner_entity_id
            )
        ]

    def list_items(self, request: ListLearningItemsRequest) -> list[LearningItemView]:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_READ)
        self._require_learner_access(actor, request.learner_entity_id)
        return [
            self._item_view(row)
            for row in self._repo.list_items(learner_entity_id=request.learner_entity_id)
        ]

    def list_assessments(self, request: ListLearningAssessmentsRequest) -> list[dict[str, Any]]:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_READ)
        self._require_learner_access(actor, request.learner_entity_id)
        rows = self._repo.list_assessments(
            learner_entity_id=request.learner_entity_id, limit=request.limit
        )
        return [
            {
                "assessment_id": str(row.id),
                "learner_entity_id": str(row.learner_entity_id),
                "evaluator_actor_id": str(row.evaluator_actor_id),
                "recorded_by_actor_id": str(row.recorded_by_actor_id),
                "assessed_at": row.assessed_at.isoformat(),
                "recorded_at": row.recorded_at.isoformat(),
                "assessment_method": row.assessment_method,
            }
            for row in rows
        ]

    def get_assessment(self, request: GetLearningAssessmentRequest) -> dict[str, Any]:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_READ)
        assessment = self._repo.get_assessment(request.assessment_id)
        if assessment is None:
            raise ValidationFailedError(
                "Unknown assessment",
                details={"assessment_id": str(request.assessment_id)},
            )
        self._require_learner_access(actor, assessment.learner_entity_id)
        results = self._repo.list_results_for_assessment(assessment.id)
        return {
            "assessment_id": str(assessment.id),
            "learner_entity_id": str(assessment.learner_entity_id),
            "evaluator_actor_id": str(assessment.evaluator_actor_id),
            "recorded_by_actor_id": str(assessment.recorded_by_actor_id),
            "assessed_at": assessment.assessed_at.isoformat(),
            "recorded_at": assessment.recorded_at.isoformat(),
            "assessment_method": assessment.assessment_method,
            "evaluation_policy_version": assessment.evaluation_policy_version,
            "evidence": dict(assessment.evidence or {}),
            "source_id": None if assessment.source_id is None else str(assessment.source_id),
            "results": [self._result_evidence_view(row) for row in results],
        }

    def get_progress(self, enrollment_id: uuid.UUID, *, actor_key: str) -> CurriculumProgressView:
        actor = self._actors.require_active_actor(actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_READ)
        enrollment = self._repo.get_enrollment(enrollment_id)
        if enrollment is None:
            raise ValidationFailedError(
                "Unknown enrollment", details={"enrollment_id": str(enrollment_id)}
            )
        self._require_learner_access(actor, enrollment.learner_entity_id)
        scope = self._repo.get_scope(enrollment.scope_id)
        if scope is None:
            raise ValidationFailedError("Scope missing", details={})
        nodes = self._repo.list_nodes(scope.id)
        assessable = [
            AssessableNode(
                node_id=n.id,
                target_entity_id=n.target_entity_id,  # type: ignore[arg-type]
                weight=n.weight if n.weight is not None else Decimal("1"),
                required_mastery=n.required_mastery,
                mandatory=n.mandatory,
                required_assessment_level=n.required_assessment_level,
            )
            for n in nodes
            if n.node_type == "target" and n.target_entity_id is not None
        ]
        targets = aggregate_duplicate_targets(
            assessable, weight_mode=scope.duplicate_weight_mode
        )
        mastery: dict[uuid.UUID, Decimal | None] = {}
        for target in targets:
            item = self._repo.get_item_for_target(
                learner_entity_id=enrollment.learner_entity_id,
                target_entity_id=target.target_entity_id,
            )
            mastery[target.target_entity_id] = (
                None if item is None else item.current_mastery
            )
        scope_ready = readiness(targets, mastery)
        coverage = scope.curriculum_coverage or "partial"
        return CurriculumProgressView(
            enrollment_id=enrollment.id,
            scope_id=scope.id,
            assessment_coverage_ratio=assessment_coverage_ratio(targets, mastery),
            average_assessed_mastery=average_assessed_mastery(targets, mastery),
            demonstrated_mastery_ratio=demonstrated_mastery_ratio(targets, mastery),
            scope_ready=scope_ready,
            curriculum_ready=curriculum_ready(
                curriculum_coverage=coverage, scope_ready=scope_ready
            ),
            curriculum_coverage=coverage,  # type: ignore[arg-type]
            completion_ratio=completion_ratio(targets, mastery),
            ready=scope_ready,
        )

    def get_mastery_as_of(
        self, request: GetLearningMasteryAsOfRequest
    ) -> dict[str, Any]:
        actor = self._actors.require_active_actor(request.actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_READ)
        item = self._repo.get_item(request.learning_item_id)
        if item is None:
            raise ValidationFailedError(
                "Unknown learning item",
                details={"learning_item_id": str(request.learning_item_id)},
            )
        self._require_learner_access(actor, item.learner_entity_id)
        points = self._repo.evidence_points_for_item(item.id)
        value = replay_mastery(
            points,
            as_of_assessed=request.as_of_assessed,
            as_of_recorded=request.as_of_recorded,
        )
        payload: dict[str, Any] = {
            "learning_item_id": str(item.id),
            "mastery": None if value is None else str(value),
            "current_mastery": (
                None if item.current_mastery is None else str(item.current_mastery)
            ),
            "mode": (
                "as_known_at"
                if request.as_of_recorded is not None
                else "retrospective"
            ),
        }
        requested_policy = request.estimation_policy_version
        compare = request.compare_shadow or (
            requested_policy is not None and requested_policy != AUTHORITATIVE_POLICY
        )
        if requested_policy is not None and requested_policy not in {
            AUTHORITATIVE_POLICY,
            *SHADOW_POLICY_IDS,
        }:
            raise ValidationFailedError(
                "Unknown estimation policy",
                details={"estimation_policy_version": requested_policy},
            )
        if not compare:
            return payload
        shadow_policy_id = (
            requested_policy
            if requested_policy in SHADOW_POLICY_IDS
            else SHADOW_POLICY_V0
        )
        shadow_rows = self._repo.shadow_evidence_for_item(item.id)
        shadow = estimate_shadow(
            shadow_rows,
            policy=resolve_shadow_policy(shadow_policy_id),
            as_of=evaluation_timestamp(
                as_of_assessed=request.as_of_assessed,
                as_of_recorded=request.as_of_recorded,
            ),
            as_of_assessed=request.as_of_assessed,
            as_of_recorded=request.as_of_recorded,
        )
        payload["authoritative_policy_version"] = AUTHORITATIVE_POLICY
        payload["shadow"] = shadow_estimate_payload(shadow)
        payload["shadow_comparators"] = [
            shadow_estimate_payload(
                estimate_shadow(
                    shadow_rows,
                    policy=resolve_shadow_policy(policy_id),
                    as_of=evaluation_timestamp(
                        as_of_assessed=request.as_of_assessed,
                        as_of_recorded=request.as_of_recorded,
                    ),
                    as_of_assessed=request.as_of_assessed,
                    as_of_recorded=request.as_of_recorded,
                )
            )
            for policy_id in SHADOW_POLICY_IDS
        ]
        return payload

    def commit_scope_tree(
        self,
        *,
        actor_key: str,
        request_id: uuid.UUID,
        idempotency_key: str,
        actions: list[dict[str, Any]],
        curriculum_entity_id: uuid.UUID,
        scope_id: uuid.UUID,
        intent: dict[str, Any],
        trace_id: str | None = None,
    ) -> LearningScopeView:
        """Atomically apply scope + nodes (+ optional publish) in one LEARNING_APPLY.

        Used by durable catalog import so a failed import cannot leave a
        partially published curriculum. Publish actions are validated against
        the in-plan tree (DB does not yet contain the new nodes).
        """
        actor = self._actors.require_active_actor(actor_key)
        self._actors.require_capability(actor, Capability.KNOWLEDGE_WRITE)
        self._require_entity(curriculum_entity_id)
        if any(a.get("type") == "publish_scope" for a in actions):
            self._validate_publish_actions(actions)
        assumptions = [entity_active_assumption(curriculum_entity_id)]
        for action in actions:
            if action.get("type") != "upsert_node":
                continue
            row = action.get("row") or {}
            if row.get("target_entity_id"):
                assumptions.append(
                    entity_active_assumption(uuid.UUID(str(row["target_entity_id"])))
                )
        self._submit(
            actor_key=actor_key,
            request_id=request_id,
            idempotency_key=idempotency_key,
            trace_id=trace_id,
            actions=actions,
            assumptions=assumptions,
            client_id_map={"scope": scope_id},
            intent=intent,
        )
        scope = self._repo.get_scope(scope_id)
        if scope is None:
            raise ValidationFailedError(
                "Scope missing after catalog tree commit",
                details={"scope_id": str(scope_id)},
            )
        return self._scope_view(scope)

    # --- internals ---

    @staticmethod
    def _validate_publish_actions(actions: list[dict[str, Any]]) -> None:
        """Validate an in-plan tree the same way publish validates a persisted tree."""
        nodes = [
            action["row"]
            for action in actions
            if action.get("type") == "upsert_node" and action.get("row")
        ]
        if not nodes:
            raise ValidationFailedError("Cannot publish empty scope", details={})
        roots = [n for n in nodes if n.get("parent_node_id") is None]
        if len(roots) != 1:
            raise ValidationFailedError(
                "Published scope must have exactly one root",
                details={"root_count": len(roots)},
            )
        by_id = {str(n["id"]): n for n in nodes}
        children: dict[str | None, list[dict[str, Any]]] = {}
        for node in nodes:
            parent = node.get("parent_node_id")
            parent_key = None if parent is None else str(parent)
            if parent_key is not None and parent_key not in by_id:
                raise ValidationFailedError(
                    "Disconnected parent reference",
                    details={"node_id": str(node["id"])},
                )
            children.setdefault(parent_key, []).append(node)
        seen: set[str] = set()
        stack = [str(roots[0]["id"])]
        while stack:
            current = stack.pop()
            if current in seen:
                raise ValidationFailedError(
                    "Cycle detected in scope tree", details={"node_id": current}
                )
            seen.add(current)
            for child in children.get(current, []):
                stack.append(str(child["id"]))
        if len(seen) != len(nodes):
            raise ValidationFailedError(
                "Disconnected branches in scope tree",
                details={"reachable": len(seen), "total": len(nodes)},
            )
        targets = [n for n in nodes if n.get("node_type") == "target"]
        if not targets:
            raise ValidationFailedError(
                "Published scope requires at least one assessable target",
                details={},
            )
        for node in targets:
            if not node.get("target_entity_id"):
                raise ValidationFailedError(
                    "Target nodes require target_entity_id",
                    details={"node_id": str(node.get("id"))},
                )

    def _submit(
        self,
        *,
        actor_key: str,
        request_id: uuid.UUID,
        idempotency_key: str,
        trace_id: str | None,
        actions: list[dict[str, Any]],
        assumptions: list[PlanAssumption],
        client_id_map: dict[str, uuid.UUID],
        intent: dict[str, Any],
        request: BaseModel | None = None,
    ) -> ExecutionPlanView:
        ops = [
            PlanOp(
                op_type=PlanOpType.LEARNING_APPLY,
                client_item_id="learning-1",
                payload={"actions": actions},
            )
        ]
        intent_json = dict(intent)
        if request is not None:
            intent_json["request_fp"] = self._request_fingerprint(request)
        view = self._plans.submit_prepared(
            actor_key=actor_key,
            request_id=request_id,
            idempotency_key=idempotency_key,
            trace_id=trace_id,
            commit_policy=CommitPolicy.AUTO,
            ops=ops,
            assumptions=assumptions,
            client_id_map=client_id_map,
            intent_json=intent_json,
        )
        if view.status != ExecutionPlanStatus.COMMITTED:
            raise ValidationFailedError(
                view.error_message or "Learning mutation did not commit",
                details={
                    "plan_id": str(view.plan_id),
                    "status": view.status.value,
                    "error_code": view.error_code,
                    "blockers": [b.model_dump(mode="json") for b in view.blockers],
                },
            )
        return view

    def _fingerprint_payload(self, payload: dict[str, Any]) -> str:
        raw = json.dumps(payload, sort_keys=True, default=str, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def _request_fingerprint(self, request: BaseModel) -> str:
        payload = request.model_dump(mode="json")
        for key in ("actor_key", "request_id", "trace_id"):
            payload.pop(key, None)
        return self._fingerprint_payload(payload)

    def _fingerprint_matches(self, stored_fp: str, request: BaseModel) -> bool:
        """Accept current fingerprints and pre-RC dumps that still included dry_run."""
        payload = request.model_dump(mode="json")
        for key in ("actor_key", "request_id", "trace_id"):
            payload.pop(key, None)
        candidates = [dict(payload)]
        if payload.get("curriculum_coverage") == "partial":
            without_coverage = dict(payload)
            without_coverage.pop("curriculum_coverage", None)
            candidates.append(without_coverage)
        for candidate in candidates:
            if self._fingerprint_payload(candidate) == stored_fp:
                return True
            for dry_run in (False, True):
                legacy = dict(candidate)
                legacy["dry_run"] = dry_run
                if self._fingerprint_payload(legacy) == stored_fp:
                    return True
        return False

    def _replay_committed(
        self, request: BaseModel, *, op: str
    ) -> ExecutionPlanView | None:
        actor_key = str(request.actor_key)
        idempotency_key = str(request.idempotency_key)
        actor = self._actors.require_active_actor(actor_key)
        plan = self._session.scalar(
            select(ExecutionPlan).where(
                ExecutionPlan.actor_id == actor.id,
                ExecutionPlan.idempotency_key == idempotency_key,
            )
        )
        if plan is None:
            return None
        stored = plan.intent_json or {}
        stored_fp = stored.get("request_fp")
        if stored.get("op") != op or (
            stored_fp is not None and not self._fingerprint_matches(str(stored_fp), request)
        ):
            raise IdempotencyKeyReusedError(
                "Idempotency key reused with a different Learning payload",
                details={
                    "idempotency_key": idempotency_key,
                    "plan_id": str(plan.id),
                },
            )
        view = self._plans.get_plan(plan.id)
        if view.status != ExecutionPlanStatus.COMMITTED:
            raise ValidationFailedError(
                view.error_message or "Learning mutation did not commit",
                details={
                    "plan_id": str(view.plan_id),
                    "status": view.status.value,
                    "error_code": view.error_code,
                },
            )
        return view

    def _require_entity(self, entity_id: uuid.UUID) -> None:
        if self._entities.get(entity_id) is None:
            raise ValidationFailedError(
                "Unknown entity", details={"entity_id": str(entity_id)}
            )

    def _require_learner_access(self, actor: Any, learner_entity_id: uuid.UUID) -> None:
        require_learner_access(actor, learner_entity_id)

    @staticmethod
    def _topo_nodes(nodes: list[LearningScopeNode]) -> list[LearningScopeNode]:
        """Parents before children so clone inserts satisfy self-FK order."""
        by_id = {n.id: n for n in nodes}
        children: dict[uuid.UUID | None, list[LearningScopeNode]] = {}
        for node in nodes:
            children.setdefault(node.parent_node_id, []).append(node)
        ordered: list[LearningScopeNode] = []
        stack = list(children.get(None, []))
        seen: set[uuid.UUID] = set()
        while stack:
            node = stack.pop(0)
            if node.id in seen:
                continue
            if node.parent_node_id is not None and node.parent_node_id not in seen:
                # Parent missing from set — keep original order fallback
                if node.parent_node_id in by_id:
                    stack.insert(0, node)
                    stack.insert(0, by_id[node.parent_node_id])
                    continue
            seen.add(node.id)
            ordered.append(node)
            stack.extend(children.get(node.id, []))
        # Any leftovers (shouldn't happen for valid trees)
        for node in nodes:
            if node.id not in seen:
                ordered.append(node)
        return ordered

    @staticmethod
    def _would_cycle(
        nodes: list[LearningScopeNode],
        *,
        node_id: uuid.UUID,
        parent_node_id: uuid.UUID | None,
    ) -> bool:
        if parent_node_id is None:
            return False
        parent_by_id = {n.id: n.parent_node_id for n in nodes}
        parent_by_id[node_id] = parent_node_id
        seen: set[uuid.UUID] = set()
        cursor: uuid.UUID | None = parent_node_id
        while cursor is not None:
            if cursor == node_id:
                return True
            if cursor in seen:
                return True
            seen.add(cursor)
            cursor = parent_by_id.get(cursor)
        return False

    @staticmethod
    def _validate_publish_tree(nodes: list[LearningScopeNode]) -> None:
        if not nodes:
            raise ValidationFailedError("Cannot publish empty scope", details={})
        roots = [n for n in nodes if n.parent_node_id is None]
        if len(roots) != 1:
            raise ValidationFailedError(
                "Published scope must have exactly one root",
                details={"root_count": len(roots)},
            )
        by_id = {n.id: n for n in nodes}
        children: dict[uuid.UUID | None, list[LearningScopeNode]] = {}
        for node in nodes:
            children.setdefault(node.parent_node_id, []).append(node)
            if node.parent_node_id is not None and node.parent_node_id not in by_id:
                raise ValidationFailedError(
                    "Disconnected parent reference",
                    details={"node_id": str(node.id)},
                )
        # reachability + cycle
        seen: set[uuid.UUID] = set()
        stack = [roots[0].id]
        while stack:
            current = stack.pop()
            if current in seen:
                raise ValidationFailedError(
                    "Cycle detected in scope tree", details={"node_id": str(current)}
                )
            seen.add(current)
            for child in children.get(current, []):
                stack.append(child.id)
        if len(seen) != len(nodes):
            raise ValidationFailedError(
                "Disconnected branches in scope tree",
                details={"reachable": len(seen), "total": len(nodes)},
            )
        targets = [n for n in nodes if n.node_type == "target"]
        if not targets:
            raise ValidationFailedError(
                "Published scope requires at least one assessable target",
                details={},
            )
        for node in targets:
            if node.target_entity_id is None:
                raise ValidationFailedError(
                    "Target node missing entity",
                    details={"node_id": str(node.id)},
                )

    @staticmethod
    def _scope_view(row: LearningScope) -> LearningScopeView:
        return LearningScopeView(
            scope_id=row.id,
            curriculum_entity_id=row.curriculum_entity_id,
            version=row.version,
            publication_status=row.publication_status,
            readiness_policy_version=row.readiness_policy_version,
            curriculum_coverage=row.curriculum_coverage,  # type: ignore[arg-type]
            published_at=row.published_at,
        )

    def _result_evidence_view(self, row: LearningAssessmentResult) -> dict[str, Any]:
        item = self._repo.get_item(row.learning_item_id)
        return {
            "result_id": str(row.id),
            "assessment_id": str(row.assessment_id),
            "learning_item_id": str(row.learning_item_id),
            "target_entity_id": None if item is None else str(item.target_entity_id),
            "score": None if row.score is None else str(row.score),
            "difficulty": row.difficulty,
            "competence_level": row.competence_level,
            "mastery_after": None if row.mastery_after is None else str(row.mastery_after),
            "mastery_policy_version": row.mastery_policy_version,
            "mastery_policy_provenance": row.mastery_policy_provenance,
            "feedback": row.feedback,
            "evidence": dict(row.evidence or {}),
            "supersedes_result_id": (
                None
                if row.supersedes_result_id is None
                else str(row.supersedes_result_id)
            ),
        }

    @staticmethod
    def _node_view(row: LearningScopeNode) -> LearningScopeNodeView:
        return LearningScopeNodeView(
            node_id=row.id,
            scope_id=row.scope_id,
            parent_node_id=row.parent_node_id,
            target_entity_id=row.target_entity_id,
            label=row.label,
            node_type=row.node_type,  # type: ignore[arg-type]
            sort_order=row.sort_order,
            weight=row.weight,
            required_mastery=row.required_mastery,
            mandatory=row.mandatory,
            required_assessment_level=row.required_assessment_level,
        )

    @staticmethod
    def _enrollment_view(row: Any) -> LearningEnrollmentView:
        return LearningEnrollmentView(
            enrollment_id=row.id,
            learner_entity_id=row.learner_entity_id,
            scope_id=row.scope_id,
            status=row.status,
            readiness_policy_version=row.readiness_policy_version,
        )

    @staticmethod
    def _item_view(row: LearningItem) -> LearningItemView:
        return LearningItemView(
            learning_item_id=row.id,
            learner_entity_id=row.learner_entity_id,
            target_entity_id=row.target_entity_id,
            current_mastery=row.current_mastery,
            mastery_policy_version=row.mastery_policy_version,
            last_assessed_at=row.last_assessed_at,
            next_review_at=row.next_review_at,
            updated_at=row.updated_at,
        )
