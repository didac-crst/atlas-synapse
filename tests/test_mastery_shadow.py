"""Shadow-mode mastery estimation. Production EMA remains authoritative."""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy.orm import Session
from tests.test_learning import (
    _create_entity,
    _ensure_actor,
    _ensure_learner_actor,
)

from semantic_memory.exceptions import UnauthorizedOperationError, ValidationFailedError
from semantic_memory.models.enums import ActorType
from semantic_memory.schemas.actors import ActorEnsureRequest
from semantic_memory.schemas.learning import (
    AssessmentResultInput,
    CorrectLearningAssessmentResultRequest,
    GetLearningMasteryAsOfRequest,
    ListLearningItemsRequest,
    RecordLearningAssessmentRequest,
)
from semantic_memory.services.actors import ActorService
from semantic_memory.services.learning import LearningService
from semantic_memory.services.learning.evidence_contract import (
    KIND_RUBRIC,
    PROVENANCE_DESIGN,
    PROVENANCE_UNKNOWN,
    parse_observation,
)
from semantic_memory.services.learning.mastery import replay_mastery
from semantic_memory.services.learning.mastery_shadow import (
    SHADOW_POLICY_BETA,
    SHADOW_POLICY_BINOMIAL,
    SHADOW_POLICY_V0,
    ShadowEvidence,
    estimate_shadow,
    resolve_shadow_policy,
)


AS_OF = datetime(2026, 12, 19, 18, 0, tzinfo=UTC)


def _row(
    n: int,
    *,
    score: str | None,
    assessed_at: datetime | None = None,
    assessment: int = 1,
    evidence: dict | None = None,
    assessment_evidence: dict | None = None,
    method: str = "quiz",
    recorded_at: datetime | None = None,
    supersedes: int | None = None,
    item: int = 99,
) -> ShadowEvidence:
    when = assessed_at or AS_OF
    return ShadowEvidence(
        result_id=uuid.UUID(int=n),
        assessment_id=uuid.UUID(int=assessment),
        learning_item_id=uuid.UUID(int=item),
        target_entity_id=uuid.UUID(int=7),
        assessed_at=when,
        recorded_at=recorded_at or when,
        score=None if score is None else Decimal(score),
        supersedes_result_id=None if supersedes is None else uuid.UUID(int=supersedes),
        difficulty=None,
        competence_level=None,
        result_evidence=evidence or {},
        assessment_evidence=assessment_evidence or {},
        assessment_method=method,
    )


def test_parser_recovers_historical_rubric_and_mcq_options() -> None:
    rubric = parse_observation(
        score=Decimal("0.6250"),
        result_evidence={
            "max": 8,
            "achieved": 5,
            "rubric": {
                "integrity_and_RPO_0to2": 1,
                "operational_DR_RTO_0to2": 1,
                "regional_reliability_0to2": 1,
                "cost_security_performance_tradeoffs_0to2": 2,
            },
        },
        assessment_evidence={},
        assessment_method="interactive_architecture_scenario_with_followups",
        difficulty=None,
        competence_level=None,
        target_entity_id=uuid.UUID(int=7),
        learning_item_id=uuid.UUID(int=99),
        result_id=uuid.UUID(int=1),
    )
    assert rubric.observation_kind == KIND_RUBRIC
    assert rubric.rubric_achieved == 5
    assert rubric.rubric_max == 8
    assert len(rubric.rubric_criteria) == 4
    assert rubric.historical_compatibility is True
    mcq = parse_observation(
        score=Decimal("1.0"),
        result_evidence={},
        assessment_evidence={
            "questions": [
                {
                    "id": "Q1",
                    "objective_entity_id": str(uuid.UUID(int=7)),
                    "options": {"A": "a", "B": "b", "C": "c", "D": "d"},
                }
            ]
        },
        assessment_method="pca_multiple_choice_scenarios_single_best_answer_with_free_text_reasoning",
        difficulty=None,
        competence_level=None,
        target_entity_id=uuid.UUID(int=7),
        learning_item_id=uuid.UUID(int=99),
        result_id=uuid.UUID(int=2),
    )
    assert mcq.question_key == "Q1"
    assert mcq.option_count == 4
    assert mcq.guess.provenance == PROVENANCE_DESIGN
    assert mcq.guess.value == Decimal("0.25")
    assert mcq.difficulty.provenance == PROVENANCE_UNKNOWN


def test_no_evidence_is_not_low_competence() -> None:
    estimate = estimate_shadow([], policy=resolve_shadow_policy(SHADOW_POLICY_V0), as_of=AS_OF)
    assert estimate.no_evidence is True
    assert estimate.low_estimated_competence is False
    assert estimate.posterior_mean is None
    assert estimate.readiness == "not_evaluated"


def test_single_correct_and_incorrect_binary() -> None:
    policy = resolve_shadow_policy(SHADOW_POLICY_V0)
    correct = estimate_shadow(
        [_row(1, score="1.0", evidence={"observation_kind": "constructed"})],
        policy=policy,
        as_of=AS_OF,
    )
    incorrect = estimate_shadow(
        [_row(2, score="0.0", evidence={"observation_kind": "constructed"})],
        policy=policy,
        as_of=AS_OF,
    )
    assert correct.no_evidence is False
    assert Decimal("0.66") <= correct.posterior_mean <= Decimal("0.67")
    assert Decimal("0.33") <= incorrect.posterior_mean <= Decimal("0.34")
    v1 = replay_mastery([])
    assert v1 is None


def test_observation_specific_guessing_and_slip() -> None:
    policy = resolve_shadow_policy(SHADOW_POLICY_V0)
    guessed = estimate_shadow(
        [
            _row(
                1,
                score="1.0",
                evidence={
                    "observation_kind": "binary",
                    "guess_probability": "0.25",
                    "question_key": "Q1",
                },
            )
        ],
        policy=policy,
        as_of=AS_OF,
    )
    slipped = estimate_shadow(
        [
            _row(
                2,
                score="0.0",
                evidence={
                    "observation_kind": "constructed",
                    "slip_probability": "0.10",
                    "question_key": "C1",
                },
            )
        ],
        policy=policy,
        as_of=AS_OF,
    )
    no_slip = estimate_shadow(
        [_row(3, score="0.0", evidence={"observation_kind": "constructed", "question_key": "C1"})],
        policy=policy,
        as_of=AS_OF,
    )
    assert guessed.posterior_mean < Decimal("0.67")
    assert slipped.posterior_mean > no_slip.posterior_mean
    assert guessed.clusters[0]["guess_provenance"] == "known"


def test_repeated_questions_across_sessions_are_discounted() -> None:
    policy = resolve_shadow_policy(SHADOW_POLICY_V0)
    repeated = estimate_shadow(
        [
            _row(1, score="1.0", assessment=1, evidence={"question_key": "Q1", "observation_kind": "constructed"}),
            _row(2, score="1.0", assessment=2, evidence={"question_key": "Q1", "observation_kind": "constructed"}),
        ],
        policy=policy,
        as_of=AS_OF,
    )
    independent = estimate_shadow(
        [
            _row(1, score="1.0", assessment=1, evidence={"question_key": "Q1", "observation_kind": "constructed"}),
            _row(2, score="1.0", assessment=2, evidence={"question_key": "Q2", "observation_kind": "constructed"}),
        ],
        policy=policy,
        as_of=AS_OF,
    )
    assert repeated.repeated_cluster_count == 1
    assert independent.independent_cluster_count == 2
    assert repeated.effective_weight < independent.effective_weight
    assert repeated.posterior_sd > independent.posterior_sd


def test_independent_observations_within_one_session() -> None:
    policy = resolve_shadow_policy(SHADOW_POLICY_V0)
    estimate = estimate_shadow(
        [
            _row(1, score="1.0", assessment=1, evidence={"question_key": "Q1", "observation_kind": "constructed"}),
            _row(2, score="1.0", assessment=1, evidence={"question_key": "Q2", "observation_kind": "constructed"}),
        ],
        policy=policy,
        as_of=AS_OF,
    )
    assert estimate.independent_cluster_count == 2
    assert estimate.repeated_cluster_count == 0
    assert estimate.effective_weight == Decimal("2.0000")


def test_correlated_rubric_criteria_and_fractional_scores() -> None:
    conservative = estimate_shadow(
        [_row(1, score="0.6250", evidence={"achieved": 5, "max": 8})],
        policy=resolve_shadow_policy(SHADOW_POLICY_V0),
        as_of=AS_OF,
    )
    independent = estimate_shadow(
        [_row(1, score="0.6250", evidence={"achieved": 5, "max": 8})],
        policy=resolve_shadow_policy(SHADOW_POLICY_BINOMIAL),
        as_of=AS_OF,
    )
    beta = estimate_shadow(
        [_row(1, score="0.6250", evidence={"achieved": 5, "max": 8})],
        policy=resolve_shadow_policy(SHADOW_POLICY_BETA),
        as_of=AS_OF,
    )
    skipped_counts = estimate_shadow(
        [_row(1, score="0.6250", evidence={})],
        policy=resolve_shadow_policy(SHADOW_POLICY_V0),
        as_of=AS_OF,
    )
    assert conservative.interpreted_observations == 1
    assert conservative.posterior_sd > independent.posterior_sd
    assert conservative.posterior_mean < independent.posterior_mean
    assert independent.posterior_mean < Decimal("0.62")
    assert beta.rubric_overdispersion == "0.20"
    assert skipped_counts.uninterpreted_fractional == 1
    assert skipped_counts.observed_score == Decimal("0.6250")
    assert skipped_counts.posterior_mean is None
    assert skipped_counts.no_evidence is False
    assert skipped_counts.missing_metadata is True


def test_missing_metadata_stays_visible() -> None:
    estimate = estimate_shadow(
        [_row(1, score="1.0")],
        policy=resolve_shadow_policy(SHADOW_POLICY_V0),
        as_of=AS_OF,
    )
    assert estimate.missing_metadata is True
    assert estimate.unknown_cluster_count == 1
    assert estimate.guess_status == PROVENANCE_UNKNOWN
    assert estimate.calibration_status == "uncalibrated"


def test_temporal_discounting_lowers_freshness_without_rewriting_score() -> None:
    policy = resolve_shadow_policy(SHADOW_POLICY_V0)
    recent = estimate_shadow(
        [_row(1, score="1.0", evidence={"observation_kind": "constructed", "question_key": "C1"})],
        policy=policy,
        as_of=AS_OF,
    )
    stale = estimate_shadow(
        [
            _row(
                1,
                score="1.0",
                assessed_at=AS_OF - timedelta(days=90),
                evidence={"observation_kind": "constructed", "question_key": "C1"},
            )
        ],
        policy=policy,
        as_of=AS_OF,
    )
    assert stale.observed_score == Decimal("1.0")
    assert stale.evidence_freshness < recent.evidence_freshness
    assert stale.effective_weight < recent.effective_weight


def test_historical_correction_and_as_of_replay() -> None:
    policy = resolve_shadow_policy(SHADOW_POLICY_V0)
    original = _row(
        1,
        score="0.0",
        assessed_at=AS_OF - timedelta(days=1),
        recorded_at=AS_OF - timedelta(days=1),
        evidence={"observation_kind": "constructed", "question_key": "C1"},
    )
    later = _row(
        2,
        score="1.0",
        assessed_at=AS_OF,
        recorded_at=AS_OF,
        evidence={"observation_kind": "constructed", "question_key": "C2"},
    )
    correction = _row(
        3,
        score="1.0",
        assessed_at=AS_OF - timedelta(days=1),
        recorded_at=AS_OF + timedelta(hours=1),
        supersedes=1,
        evidence={"observation_kind": "constructed", "question_key": "C1"},
    )
    known_before = estimate_shadow(
        [original, later, correction],
        policy=policy,
        as_of=AS_OF,
        as_of_recorded=AS_OF,
    )
    retrospective = estimate_shadow(
        [original, later, correction],
        policy=policy,
        as_of=AS_OF + timedelta(hours=1),
        as_of_assessed=AS_OF,
    )
    assert known_before.interpreted_observations == 2
    assert retrospective.interpreted_observations == 2
    assert retrospective.posterior_mean > known_before.posterior_mean


def test_numerical_results_are_deterministic() -> None:
    policy = resolve_shadow_policy(SHADOW_POLICY_V0)
    rows = [
        _row(2, score="0.0", assessment=2, evidence={"question_key": "Q2", "observation_kind": "binary", "guess_probability": "0.25"}),
        _row(1, score="1.0", assessment=1, evidence={"question_key": "Q1", "observation_kind": "binary", "guess_probability": "0.25"}),
    ]
    left = estimate_shadow(rows, policy=policy, as_of=AS_OF)
    right = estimate_shadow(list(reversed(rows)), policy=policy, as_of=AS_OF)
    assert left.posterior_mean == right.posterior_mean
    assert left.posterior_sd == right.posterior_sd


def test_shadow_history_performance_scales() -> None:
    policy = resolve_shadow_policy(SHADOW_POLICY_V0)
    rows = [
        _row(
            i,
            score="1.0" if i % 2 == 0 else "0.0",
            assessment=i,
            evidence={"question_key": f"Q{i}", "observation_kind": "constructed"},
        )
        for i in range(1, 81)
    ]
    started = time.perf_counter()
    estimate = estimate_shadow(rows, policy=policy, as_of=AS_OF)
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert estimate.interpreted_observations == 80
    assert elapsed_ms < 2000


def _record(
    svc: LearningService,
    *,
    learner_key: str,
    learner: uuid.UUID,
    target: uuid.UUID,
    score: str,
    evidence: dict | None = None,
    method: str = "quiz",
    assessed_at: datetime | None = None,
) -> dict:
    return svc.record_assessment(
        RecordLearningAssessmentRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            learner_entity_id=learner,
            assessed_at=assessed_at or datetime.now(UTC),
            assessment_method=method,
            results=[
                AssessmentResultInput(
                    target_entity_id=target,
                    score=Decimal(score),
                    evidence=evidence or {},
                )
            ],
        )
    )


def test_read_interface_preserves_legacy_response_and_adds_shadow(db_session: Session) -> None:
    _ensure_actor(db_session)
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    svc = LearningService(db_session)
    _record(
        svc,
        learner_key=learner_key,
        learner=learner,
        target=target,
        score="0.6250",
        evidence={"achieved": 5, "max": 8, "observation_kind": "rubric"},
        method="architecture",
    )
    item = svc.list_items(
        ListLearningItemsRequest(actor_key=learner_key, learner_entity_id=learner)
    )[0]
    before = item.current_mastery
    legacy = svc.get_mastery_as_of(
        GetLearningMasteryAsOfRequest(
            actor_key=learner_key, learning_item_id=item.learning_item_id
        )
    )
    assert set(legacy) == {"learning_item_id", "mastery", "current_mastery", "mode"}
    assert Decimal(str(legacy["mastery"])) == Decimal("0.6250")
    compared = svc.get_mastery_as_of(
        GetLearningMasteryAsOfRequest(
            actor_key=learner_key,
            learning_item_id=item.learning_item_id,
            compare_shadow=True,
        )
    )
    assert compared["mastery"] == legacy["mastery"]
    assert compared["shadow"]["authoritative"] is False
    assert compared["shadow"]["calibration_status"] == "uncalibrated"
    assert compared["shadow"]["interpreted_observations"] == 1
    assert len(compared["shadow_comparators"]) == 3
    after = svc.list_items(
        ListLearningItemsRequest(actor_key=learner_key, learner_entity_id=learner)
    )[0]
    assert after.current_mastery == before


def test_shadow_as_of_respects_correction(db_session: Session) -> None:
    _ensure_actor(db_session)
    learner = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    svc = LearningService(db_session)
    first = _record(
        svc,
        learner_key=learner_key,
        learner=learner,
        target=target,
        score="0.0",
        evidence={"observation_kind": "constructed", "question_key": "C1"},
        assessed_at=datetime(2026, 12, 18, tzinfo=UTC),
    )
    checkpoint = datetime.now(UTC)
    svc.correct_result(
        CorrectLearningAssessmentResultRequest(
            actor_key=learner_key,
            request_id=uuid.uuid4(),
            idempotency_key=str(uuid.uuid4()),
            supersedes_result_id=uuid.UUID(first["result_ids"][0]),
            score=Decimal("1.0"),
            evidence={"observation_kind": "constructed", "question_key": "C1"},
            assessed_at=datetime(2026, 12, 18, tzinfo=UTC),
        )
    )
    item = svc.list_items(
        ListLearningItemsRequest(actor_key=learner_key, learner_entity_id=learner)
    )[0]
    known_then = svc.get_mastery_as_of(
        GetLearningMasteryAsOfRequest(
            actor_key=learner_key,
            learning_item_id=item.learning_item_id,
            as_of_recorded=checkpoint,
            compare_shadow=True,
        )
    )
    retrospective = svc.get_mastery_as_of(
        GetLearningMasteryAsOfRequest(
            actor_key=learner_key,
            learning_item_id=item.learning_item_id,
            compare_shadow=True,
        )
    )
    assert Decimal(str(known_then["mastery"])) == Decimal("0.0")
    assert Decimal(str(retrospective["mastery"])) == Decimal("1.0")
    assert Decimal(known_then["shadow"]["posterior_mean"]) < Decimal(
        retrospective["shadow"]["posterior_mean"]
    )


def test_shadow_authorization_and_unknown_policy(db_session: Session) -> None:
    _ensure_actor(db_session)
    learner = _create_entity(db_session, class_key="Person")
    other = _create_entity(db_session, class_key="Person")
    target = _create_entity(db_session, class_key="Document")
    learner_key = _ensure_learner_actor(db_session, learner)
    ActorService(db_session).ensure(
        ActorEnsureRequest(key="intruder", actor_type=ActorType.AGENT)
    )
    svc = LearningService(db_session)
    _record(
        svc,
        learner_key=learner_key,
        learner=learner,
        target=target,
        score="1.0",
        evidence={"observation_kind": "constructed", "question_key": "C1"},
    )
    item = svc.list_items(
        ListLearningItemsRequest(actor_key=learner_key, learner_entity_id=learner)
    )[0]
    with pytest.raises(UnauthorizedOperationError):
        svc.get_mastery_as_of(
            GetLearningMasteryAsOfRequest(
                actor_key="intruder",
                learning_item_id=item.learning_item_id,
                compare_shadow=True,
            )
        )
    with pytest.raises(ValidationFailedError):
        svc.get_mastery_as_of(
            GetLearningMasteryAsOfRequest(
                actor_key=learner_key,
                learning_item_id=item.learning_item_id,
                estimation_policy_version="not-a-policy",
            )
        )
    _ = other
