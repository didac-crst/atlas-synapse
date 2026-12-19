"""Versioned Learning evidence contract over existing JSONB storage.

Historical rows are interpreted, never rewritten. Missing metadata stays
missing. ChatGPT and estimators must not invent difficulty, guessing, slip, or
correlation coefficients and present them as measured facts.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import UUID

EVIDENCE_CONTRACT_VERSION = "learning-evidence-v1"

PROVENANCE_KNOWN = "known"
PROVENANCE_DESIGN = "design_derived"
PROVENANCE_POLICY = "policy_assumption"
PROVENANCE_UNKNOWN = "unknown"
PROVENANCE_NOT_APPLICABLE = "not_applicable"

KIND_BINARY = "binary"
KIND_CONSTRUCTED = "constructed"
KIND_RUBRIC = "rubric"
KIND_FRACTIONAL = "fractional_unstructured"
KIND_UNSCORED = "unscored"
KIND_UNKNOWN = "unknown"

CLUSTER_KNOWN = "known"
CLUSTER_UNKNOWN = "unknown"


@dataclass(frozen=True)
class ParameterValue:
    value: Decimal | None
    provenance: str


@dataclass(frozen=True)
class ParsedObservation:
    contract_version: str
    observation_kind: str
    question_key: str | None
    question_version: str | None
    cluster_key: str | None
    cluster_status: str
    option_count: int | None
    guess: ParameterValue
    slip: ParameterValue
    rubric_achieved: int | None
    rubric_max: int | None
    rubric_criteria: list[dict[str, Any]] = field(default_factory=list)
    difficulty: ParameterValue = field(
        default_factory=lambda: ParameterValue(None, PROVENANCE_UNKNOWN)
    )
    cognitive_level: ParameterValue = field(
        default_factory=lambda: ParameterValue(None, PROVENANCE_UNKNOWN)
    )
    historical_compatibility: bool = True


def _as_dict(value: Any) -> dict[str, Any]:
    return dict(value) if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return list(value) if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _int(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _nested_contract(evidence: dict[str, Any]) -> dict[str, Any]:
    nested = evidence.get("learning_evidence")
    if isinstance(nested, dict):
        return nested
    return evidence


def _option_count(question: dict[str, Any], contract: dict[str, Any]) -> int | None:
    explicit = _int(contract.get("option_count") or question.get("option_count"))
    if explicit is not None and explicit > 0:
        return explicit
    options = question.get("options")
    if isinstance(options, dict) and options:
        return len(options)
    if isinstance(options, list) and options:
        return len(options)
    return None


def _match_question(
    assessment_evidence: dict[str, Any],
    *,
    target_entity_id: UUID | None,
    question_key: str | None,
) -> dict[str, Any]:
    questions = _as_list(assessment_evidence.get("questions"))
    if question_key:
        for item in questions:
            if isinstance(item, dict) and _text(item.get("id") or item.get("question_key")) == question_key:
                return item
    if target_entity_id is not None:
        target = str(target_entity_id)
        for item in questions:
            if isinstance(item, dict) and _text(item.get("objective_entity_id")) == target:
                return item
    if len(questions) == 1 and isinstance(questions[0], dict):
        return questions[0]
    return {}


def _rubric_counts(contract: dict[str, Any], evidence: dict[str, Any]) -> tuple[int | None, int | None, list[dict[str, Any]]]:
    rubric = contract.get("rubric")
    if not isinstance(rubric, dict):
        rubric = evidence.get("rubric") if isinstance(evidence.get("rubric"), dict) else {}
    achieved = _int(
        contract.get("rubric_achieved")
        or contract.get("achieved")
        or rubric.get("achieved")
        or evidence.get("achieved")
    )
    maximum = _int(
        contract.get("rubric_max")
        or contract.get("max")
        or rubric.get("max")
        or evidence.get("max")
    )
    criteria_raw = contract.get("rubric_criteria") or rubric.get("criteria") or evidence.get("criteria")
    criteria = [item for item in _as_list(criteria_raw) if isinstance(item, dict)]
    if not criteria and isinstance(rubric, dict):
        recovered = []
        for key, value in rubric.items():
            if key in {"achieved", "max", "criteria"}:
                continue
            score = _decimal(value)
            if score is None:
                continue
            recovered.append({"criterion": str(key), "score": str(score)})
        criteria = recovered
    if (achieved is None or maximum is None) and criteria:
        scored = [_decimal(item.get("score") if "score" in item else item.get("achieved")) for item in criteria]
        maxima = [_decimal(item.get("max") if "max" in item else item.get("maximum")) for item in criteria]
        if scored and all(value is not None for value in scored) and all(
            value is not None for value in maxima
        ):
            achieved = int(sum(scored, Decimal("0")))
            maximum = int(sum(maxima, Decimal("0")))
    return achieved, maximum, criteria


def _guess_from_metadata(
    contract: dict[str, Any],
    question: dict[str, Any],
    *,
    observation_kind: str,
    option_count: int | None,
) -> ParameterValue:
    explicit = _decimal(contract.get("guess_probability") or question.get("guess_probability"))
    if explicit is not None:
        return ParameterValue(explicit, PROVENANCE_KNOWN)
    source = _text(contract.get("guess_source") or question.get("guess_source"))
    if option_count and option_count > 1 and observation_kind == KIND_BINARY:
        return ParameterValue(Decimal("1") / Decimal(option_count), PROVENANCE_DESIGN)
    if observation_kind in {KIND_CONSTRUCTED, KIND_RUBRIC}:
        return ParameterValue(Decimal("0"), PROVENANCE_NOT_APPLICABLE)
    if source == "design" and option_count and option_count > 1:
        return ParameterValue(Decimal("1") / Decimal(option_count), PROVENANCE_DESIGN)
    return ParameterValue(None, PROVENANCE_UNKNOWN)


def _slip_from_metadata(contract: dict[str, Any], question: dict[str, Any]) -> ParameterValue:
    explicit = _decimal(contract.get("slip_probability") or question.get("slip_probability"))
    if explicit is not None:
        return ParameterValue(explicit, PROVENANCE_KNOWN)
    return ParameterValue(None, PROVENANCE_UNKNOWN)


def _difficulty(contract: dict[str, Any], column_value: str | None) -> ParameterValue:
    raw = contract.get("difficulty")
    if raw is None:
        raw = column_value
    numeric = _decimal(raw)
    if numeric is not None:
        return ParameterValue(numeric, PROVENANCE_KNOWN)
    if _text(raw) is not None:
        # Free-text difficulty is retained as captured metadata, not a numeric
        # calibration input. The estimator leaves it unused.
        return ParameterValue(None, PROVENANCE_KNOWN)
    return ParameterValue(None, PROVENANCE_UNKNOWN)


def _cognitive_level(contract: dict[str, Any], column_value: str | None) -> ParameterValue:
    raw = _text(contract.get("cognitive_level") or contract.get("competence_level") or column_value)
    if raw is None:
        return ParameterValue(None, PROVENANCE_UNKNOWN)
    return ParameterValue(None, PROVENANCE_KNOWN)


def parse_observation(
    *,
    score: Decimal | None,
    result_evidence: dict[str, Any] | None,
    assessment_evidence: dict[str, Any] | None,
    assessment_method: str | None,
    difficulty: str | None,
    competence_level: str | None,
    target_entity_id: UUID | None,
    learning_item_id: UUID,
    result_id: UUID,
) -> ParsedObservation:
    """Interpret stored evidence without rewriting historical rows."""
    result_payload = _as_dict(result_evidence)
    assessment_payload = _as_dict(assessment_evidence)
    contract = _nested_contract(result_payload)
    historical = contract.get("contract_version") != EVIDENCE_CONTRACT_VERSION
    question_key = _text(
        contract.get("question_key")
        or contract.get("question_id")
        or result_payload.get("question_key")
        or result_payload.get("question_id")
    )
    question = _match_question(
        assessment_payload, target_entity_id=target_entity_id, question_key=question_key
    )
    if question_key is None:
        question_key = _text(question.get("question_key") or question.get("id"))
    question_version = _text(
        contract.get("question_version") or question.get("question_version")
    )
    achieved, maximum, criteria = _rubric_counts(contract, result_payload)
    option_count = _option_count(question, contract)
    explicit_kind = _text(contract.get("observation_kind") or result_payload.get("observation_kind"))
    method = (assessment_method or "").lower()
    if score is None:
        kind = KIND_UNSCORED
    elif explicit_kind in {
        KIND_BINARY,
        KIND_CONSTRUCTED,
        KIND_RUBRIC,
        KIND_FRACTIONAL,
        KIND_UNSCORED,
    }:
        kind = explicit_kind
    elif achieved is not None and maximum is not None:
        kind = KIND_RUBRIC
    elif score in {Decimal("0"), Decimal("1"), Decimal("0.0"), Decimal("1.0")}:
        if "multiple_choice" in method or option_count:
            kind = KIND_BINARY
        elif "architecture" in method or "constructed" in method:
            kind = KIND_CONSTRUCTED
        else:
            kind = KIND_BINARY
    else:
        kind = KIND_FRACTIONAL
    cluster_key = _text(contract.get("cluster_key") or result_payload.get("cluster_key"))
    if cluster_key is None and question_key is not None:
        version_part = question_version or "unversioned"
        cluster_key = f"{learning_item_id}:{question_key}:{version_part}"
    cluster_status = CLUSTER_KNOWN if cluster_key is not None else CLUSTER_UNKNOWN
    if cluster_key is None:
        # Unknown independence remains unknown. The estimator uses result
        # identity only as a replay key, not as a claim of independence.
        cluster_key = None
    return ParsedObservation(
        contract_version=_text(contract.get("contract_version")) or (
            EVIDENCE_CONTRACT_VERSION if not historical else "historical-unversioned"
        ),
        observation_kind=kind,
        question_key=question_key,
        question_version=question_version,
        cluster_key=cluster_key,
        cluster_status=cluster_status,
        option_count=option_count,
        guess=_guess_from_metadata(
            contract, question, observation_kind=kind, option_count=option_count
        ),
        slip=_slip_from_metadata(contract, question),
        rubric_achieved=achieved,
        rubric_max=maximum,
        rubric_criteria=criteria,
        difficulty=_difficulty(contract, difficulty),
        cognitive_level=_cognitive_level(contract, competence_level),
        historical_compatibility=historical,
    )
