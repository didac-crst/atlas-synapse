"""Deterministic mastery replay (Milestone L).

current_mastery = f(active evidence ordered by assessed_at) from unknown initial
state — never incremental-from-stored. Order of recording must not change the
result for the same evidence set.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from uuid import UUID

DEFAULT_MASTERY_POLICY = "v1_ema_replay"
DEFAULT_ALPHA = Decimal("0.5")


@dataclass(frozen=True)
class EvidencePoint:
    result_id: UUID
    assessment_id: UUID
    assessed_at: datetime
    recorded_at: datetime
    score: Decimal | None
    supersedes_result_id: UUID | None = None


def active_evidence(points: list[EvidencePoint]) -> list[EvidencePoint]:
    """Drop evidence superseded by another point in the set."""
    superseded = {
        p.supersedes_result_id for p in points if p.supersedes_result_id is not None
    }
    return [p for p in points if p.result_id not in superseded]


def replay_mastery(
    points: list[EvidencePoint],
    *,
    alpha: Decimal = DEFAULT_ALPHA,
    as_of_assessed: datetime | None = None,
    as_of_recorded: datetime | None = None,
) -> Decimal | None:
    """Return mastery in [0,1] or None (unknown).

    as_of_assessed: retrospective estimate using corrections, assessed_at ≤ T
    as_of_recorded: as-known-at using recorded_at ≤ T (and only evidence known then)
    """
    filtered = list(points)
    if as_of_recorded is not None:
        filtered = [p for p in filtered if p.recorded_at <= as_of_recorded]
    if as_of_assessed is not None:
        filtered = [p for p in filtered if p.assessed_at <= as_of_assessed]
    active = active_evidence(filtered)
    ordered = sorted(
        active, key=lambda p: (p.assessed_at, str(p.assessment_id), str(p.result_id))
    )
    mastery: Decimal | None = None
    for point in ordered:
        if point.score is None:
            continue
        score = _clamp01(point.score)
        if mastery is None:
            mastery = score
        else:
            mastery = _clamp01(alpha * score + (Decimal("1") - alpha) * mastery)
    return mastery


def recording_time_mastery_after(
    prior_active: list[EvidencePoint],
    new_score: Decimal,
    *,
    alpha: Decimal = DEFAULT_ALPHA,
) -> Decimal:
    """Estimate produced when recording one new scored result (as-known-when-recorded)."""
    prior = replay_mastery(prior_active, alpha=alpha)
    score = _clamp01(new_score)
    if prior is None:
        return score
    return _clamp01(alpha * score + (Decimal("1") - alpha) * prior)


def _clamp01(value: Decimal) -> Decimal:
    if value < 0:
        return Decimal("0")
    if value > 1:
        return Decimal("1")
    return value
