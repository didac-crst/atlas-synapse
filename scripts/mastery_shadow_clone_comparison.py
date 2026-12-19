#!/usr/bin/env python3
"""Compare authoritative EMA with shadow estimators on a Learning clone.

Read-only. Does not write mastery, readiness, or assessment evidence.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import create_engine, text

from semantic_memory.services.learning.mastery_shadow import (
    SHADOW_POLICY_IDS,
    ShadowEvidence,
    estimate_shadow,
    evaluation_timestamp,
    replay_authoritative,
    resolve_shadow_policy,
    shadow_estimate_payload,
)


def _engine():
    url = os.environ["DATABASE_URL"]
    return create_engine(url)


def main() -> None:
    engine = _engine()
    as_of = datetime.now(UTC)
    report: dict[str, object] = {
        "as_of": as_of.isoformat(),
        "authoritative_policy": "v1_ema_replay",
        "shadow_policies": list(SHADOW_POLICY_IDS),
        "items": [],
    }
    with engine.connect() as conn:
        items = conn.execute(
            text(
                """
                SELECT i.id, i.current_mastery, i.mastery_policy_version,
                       i.target_entity_id, i.learner_entity_id
                FROM learning_item i
                WHERE i.current_mastery IS NOT NULL
                ORDER BY i.id
                """
            )
        ).mappings().all()
        for item in items:
            rows = conn.execute(
                text(
                    """
                    SELECT r.id, r.assessment_id, r.learning_item_id, i.target_entity_id,
                           a.assessed_at, a.recorded_at, r.score, r.supersedes_result_id,
                           r.difficulty, r.competence_level, r.evidence AS result_evidence,
                           a.evidence AS assessment_evidence, a.assessment_method
                    FROM learning_assessment_result r
                    JOIN learning_assessment a ON a.id = r.assessment_id
                    JOIN learning_item i ON i.id = r.learning_item_id
                    WHERE r.learning_item_id = :item_id
                    """
                ),
                {"item_id": item["id"]},
            ).mappings().all()
            evidence = [
                ShadowEvidence(
                    result_id=row["id"],
                    assessment_id=row["assessment_id"],
                    learning_item_id=row["learning_item_id"],
                    target_entity_id=row["target_entity_id"],
                    assessed_at=row["assessed_at"],
                    recorded_at=row["recorded_at"],
                    score=None if row["score"] is None else Decimal(str(row["score"])),
                    supersedes_result_id=row["supersedes_result_id"],
                    difficulty=row["difficulty"],
                    competence_level=row["competence_level"],
                    result_evidence=dict(row["result_evidence"] or {}),
                    assessment_evidence=dict(row["assessment_evidence"] or {}),
                    assessment_method=row["assessment_method"],
                )
                for row in rows
            ]
            ema = replay_authoritative(
                evidence, as_of_assessed=None, as_of_recorded=None
            )
            shadows = {
                policy_id: shadow_estimate_payload(
                    estimate_shadow(
                        evidence,
                        policy=resolve_shadow_policy(policy_id),
                        as_of=evaluation_timestamp(
                            as_of_assessed=None, as_of_recorded=None, now=as_of
                        ),
                    )
                )
                for policy_id in SHADOW_POLICY_IDS
            }
            default = shadows["shadow-likelihood-v0"]
            report["items"].append(
                {
                    "learning_item_id": str(item["id"]),
                    "target_entity_id": str(item["target_entity_id"]),
                    "ema_current_mastery": None
                    if item["current_mastery"] is None
                    else str(item["current_mastery"]),
                    "ema_replay": None if ema is None else str(ema),
                    "observed_score": default["observed_score"],
                    "shadow_default": default,
                    "shadow_comparators": shadows,
                    "ema_minus_shadow_mean": (
                        None
                        if ema is None or default["posterior_mean"] is None
                        else str(Decimal(str(ema)) - Decimal(default["posterior_mean"]))
                    ),
                }
            )
    print(json.dumps(report, indent=2, default=str))


if __name__ == "__main__":
    main()
