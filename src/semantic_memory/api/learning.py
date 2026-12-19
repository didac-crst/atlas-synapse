"""HTTP API for Learning (Milestone L)."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from semantic_memory.api.transactions import run_audited_mutation
from semantic_memory.db import get_db_session
from semantic_memory.schemas.learning import (
    CloneLearningScopeRequest,
    CorrectLearningAssessmentResultRequest,
    CurriculumProgressView,
    EnrollLearningScopeRequest,
    GetCurriculumProgressRequest,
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
from semantic_memory.services.learning import LearningService

router = APIRouter(prefix="/v1/learning", tags=["learning"])
DbSession = Annotated[Session, Depends(get_db_session)]


@router.post("/scopes", response_model=LearningScopeView)
def create_learning_scope(
    request: UpsertLearningScopeRequest, session: DbSession
) -> LearningScopeView:
    return run_audited_mutation(
        session, lambda: LearningService(session).create_scope(request)
    )


@router.post("/scopes/nodes", response_model=LearningScopeNodeView)
def upsert_learning_scope_node(
    request: UpsertLearningScopeNodeRequest, session: DbSession
) -> LearningScopeNodeView:
    return run_audited_mutation(
        session, lambda: LearningService(session).upsert_node(request)
    )


@router.post("/scopes/publish", response_model=LearningScopeView)
def publish_learning_scope(
    request: PublishLearningScopeRequest, session: DbSession
) -> LearningScopeView:
    return run_audited_mutation(
        session, lambda: LearningService(session).publish_scope(request)
    )


@router.post("/scopes/clone", response_model=LearningScopeView)
def clone_learning_scope(
    request: CloneLearningScopeRequest, session: DbSession
) -> LearningScopeView:
    return run_audited_mutation(
        session, lambda: LearningService(session).clone_scope(request)
    )


@router.post("/scopes/list", response_model=list[LearningScopeView])
def list_learning_scopes(
    request: ListLearningScopesRequest, session: DbSession
) -> list[LearningScopeView]:
    return LearningService(session).list_scopes(request)


@router.post("/scopes/tree")
def get_learning_scope_tree(
    request: GetLearningScopeTreeRequest, session: DbSession
) -> dict[str, Any]:
    return LearningService(session).get_scope_tree(request)


@router.post("/enrollments", response_model=LearningEnrollmentView)
def enroll_learning_scope(
    request: EnrollLearningScopeRequest, session: DbSession
) -> LearningEnrollmentView:
    return run_audited_mutation(
        session, lambda: LearningService(session).enroll(request)
    )


@router.post("/enrollments/migrate", response_model=LearningEnrollmentView)
def migrate_learning_enrollment(
    request: MigrateLearningEnrollmentRequest, session: DbSession
) -> LearningEnrollmentView:
    return run_audited_mutation(
        session, lambda: LearningService(session).migrate_enrollment(request)
    )


@router.post("/enrollments/list", response_model=list[LearningEnrollmentView])
def list_learning_enrollments(
    request: ListLearningEnrollmentsRequest, session: DbSession
) -> list[LearningEnrollmentView]:
    return LearningService(session).list_enrollments(request)


@router.post("/items", response_model=LearningItemView)
def upsert_learning_item(
    request: UpsertLearningItemRequest, session: DbSession
) -> LearningItemView:
    return run_audited_mutation(
        session, lambda: LearningService(session).upsert_item(request)
    )


@router.post("/items/list", response_model=list[LearningItemView])
def list_learning_items(
    request: ListLearningItemsRequest, session: DbSession
) -> list[LearningItemView]:
    return LearningService(session).list_items(request)


@router.post("/assessments")
def record_learning_assessment(
    request: RecordLearningAssessmentRequest, session: DbSession
) -> dict[str, Any]:
    return run_audited_mutation(
        session, lambda: LearningService(session).record_assessment(request)
    )


@router.post("/assessments/correct")
def correct_learning_assessment_result(
    request: CorrectLearningAssessmentResultRequest, session: DbSession
) -> dict[str, Any]:
    return run_audited_mutation(
        session, lambda: LearningService(session).correct_result(request)
    )


@router.post("/assessments/list")
def list_learning_assessments(
    request: ListLearningAssessmentsRequest, session: DbSession
) -> list[dict[str, Any]]:
    return LearningService(session).list_assessments(request)


@router.post("/assessments/get")
def get_learning_assessment(
    request: GetLearningAssessmentRequest, session: DbSession
) -> dict[str, Any]:
    return LearningService(session).get_assessment(request)


@router.post("/progress", response_model=CurriculumProgressView)
def get_curriculum_progress(
    request: GetCurriculumProgressRequest, session: DbSession
) -> CurriculumProgressView:
    return LearningService(session).get_progress(
        request.enrollment_id, actor_key=request.actor_key
    )


@router.post("/mastery/as-of")
def get_learning_mastery_as_of(
    request: GetLearningMasteryAsOfRequest, session: DbSession
) -> dict[str, Any]:
    return LearningService(session).get_mastery_as_of(request)
