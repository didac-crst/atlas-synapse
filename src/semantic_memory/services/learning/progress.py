"""Calculated curriculum completion / readiness (not stored mastery)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID


@dataclass(frozen=True)
class AssessableNode:
    node_id: UUID
    target_entity_id: UUID
    weight: Decimal
    required_mastery: Decimal | None
    mandatory: bool
    required_assessment_level: str | None


@dataclass(frozen=True)
class AggregatedTarget:
    target_entity_id: UUID
    weight: Decimal
    required_mastery: Decimal | None
    mandatory: bool
    required_assessment_level: str | None


def aggregate_duplicate_targets(
    nodes: list[AssessableNode], *, weight_mode: str = "sum"
) -> list[AggregatedTarget]:
    by_target: dict[UUID, list[AssessableNode]] = {}
    for node in nodes:
        by_target.setdefault(node.target_entity_id, []).append(node)
    out: list[AggregatedTarget] = []
    for target_id, group in by_target.items():
        weights = [n.weight if n.weight is not None else Decimal("1") for n in group]
        weight = max(weights) if weight_mode == "max" else sum(weights, Decimal("0"))
        reqs = [n.required_mastery for n in group if n.required_mastery is not None]
        levels = [n.required_assessment_level for n in group if n.required_assessment_level]
        out.append(
            AggregatedTarget(
                target_entity_id=target_id,
                weight=weight,
                required_mastery=max(reqs) if reqs else None,
                mandatory=any(n.mandatory for n in group),
                required_assessment_level=max(levels) if levels else None,
            )
        )
    return out


def _total_weight(targets: list[AggregatedTarget]) -> Decimal:
    return sum((t.weight for t in targets), Decimal("0"))


def assessment_coverage_ratio(
    targets: list[AggregatedTarget],
    mastery_by_target: dict[UUID, Decimal | None],
) -> Decimal:
    """Assessed target weight / total target weight.

    A target is assessed when mastery is not None. Unknown (NULL) is unassessed,
    not zero. Empty scope (zero total weight) returns 0.
    """
    total = _total_weight(targets)
    if total <= 0:
        return Decimal("0")
    assessed = Decimal("0")
    for target in targets:
        if mastery_by_target.get(target.target_entity_id) is not None:
            assessed += target.weight
    return assessed / total


def average_assessed_mastery(
    targets: list[AggregatedTarget],
    mastery_by_target: dict[UUID, Decimal | None],
) -> Decimal | None:
    """Weight-averaged mastery of assessed targets only.

    Returns None when no target has assessment evidence. Unassessed targets are
    excluded from both numerator and denominator.
    """
    assessed_weight = Decimal("0")
    earned = Decimal("0")
    for target in targets:
        mastery = mastery_by_target.get(target.target_entity_id)
        if mastery is None:
            continue
        assessed_weight += target.weight
        earned += target.weight * mastery
    if assessed_weight <= 0:
        return None
    return earned / assessed_weight


def demonstrated_mastery_ratio(
    targets: list[AggregatedTarget],
    mastery_by_target: dict[UUID, Decimal | None],
) -> Decimal:
    """Weight-averaged demonstrated mastery across the enrolled scope.

    Unassessed targets contribute 0 demonstrated credit. Item mastery stays NULL;
    this metric does not rewrite unknown as a stored score. Empty scope returns 0.
    """
    total = _total_weight(targets)
    if total <= 0:
        return Decimal("0")
    earned = Decimal("0")
    for target in targets:
        mastery = mastery_by_target.get(target.target_entity_id)
        if mastery is None:
            continue
        earned += target.weight * mastery
    return earned / total


def completion_ratio(
    targets: list[AggregatedTarget],
    mastery_by_target: dict[UUID, Decimal | None],
) -> Decimal:
    total = sum((t.weight for t in targets), Decimal("0"))
    if total <= 0:
        return Decimal("0")
    earned = Decimal("0")
    for target in targets:
        mastery = mastery_by_target.get(target.target_entity_id)
        if mastery is None:
            continue
        if target.required_mastery is not None and mastery < target.required_mastery:
            continue
        if target.required_mastery is None and mastery < Decimal("1"):
            # Without threshold, count partial weight by mastery
            earned += target.weight * mastery
        else:
            earned += target.weight
    return earned / total


def curriculum_ready(*, curriculum_coverage: str, scope_ready: bool) -> bool:
    """Full-curriculum readiness requires an explicit complete coverage marker.

    A partial enrolled scope cannot imply certification or complete-curriculum
    readiness, even when every currently imported target is mastered.
    """
    return curriculum_coverage == "complete" and scope_ready


def readiness(
    targets: list[AggregatedTarget],
    mastery_by_target: dict[UUID, Decimal | None],
) -> bool:
    for target in targets:
        if not target.mandatory:
            continue
        mastery = mastery_by_target.get(target.target_entity_id)
        if mastery is None:
            return False
        threshold = target.required_mastery if target.required_mastery is not None else Decimal("1")
        if mastery < threshold:
            return False
    return True
