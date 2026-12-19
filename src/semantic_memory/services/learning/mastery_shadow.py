"""Read-only shadow mastery estimator. Production replay_mastery is unchanged."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from math import comb, exp, lgamma, log, pow, sqrt
from typing import Any
from uuid import UUID

from semantic_memory.services.learning.evidence_contract import (
    CLUSTER_KNOWN,
    KIND_BINARY,
    KIND_CONSTRUCTED,
    KIND_FRACTIONAL,
    KIND_RUBRIC,
    KIND_UNSCORED,
    PROVENANCE_POLICY,
    PROVENANCE_UNKNOWN,
    ParsedObservation,
    parse_observation,
)
from semantic_memory.services.learning.mastery import (
    DEFAULT_MASTERY_POLICY,
    EvidencePoint,
    active_evidence,
    replay_mastery,
)

GRID_SIZE = 1001
RUBRIC_INDEPENDENT_BINOMIAL = "independent_binomial"
RUBRIC_QUASI_BINOMIAL = "quasi_binomial"
RUBRIC_BETA_BINOMIAL = "beta_binomial"

SHADOW_POLICY_V0 = "shadow-likelihood-v0"
SHADOW_POLICY_BINOMIAL = "shadow-likelihood-v0-independent-binomial"
SHADOW_POLICY_BETA = "shadow-likelihood-v0-beta-binomial-d020"
SHADOW_POLICY_IDS = (
    SHADOW_POLICY_V0,
    SHADOW_POLICY_BINOMIAL,
    SHADOW_POLICY_BETA,
)


@dataclass(frozen=True)
class ShadowPolicy:
    policy_id: str
    prior_alpha: Decimal
    prior_beta: Decimal
    evidence_half_life_days: Decimal
    assumed_slip: Decimal
    unknown_guess: Decimal
    diminishing_return: Decimal
    mastery_threshold: Decimal
    rubric_model: str
    rubric_overdispersion: Decimal
    grid_size: int = GRID_SIZE
    calibration_status: str = "uncalibrated"


@dataclass(frozen=True)
class ShadowEvidence:
    result_id: UUID
    assessment_id: UUID
    learning_item_id: UUID
    target_entity_id: UUID | None
    assessed_at: datetime
    recorded_at: datetime
    score: Decimal | None
    supersedes_result_id: UUID | None
    difficulty: str | None
    competence_level: str | None
    result_evidence: dict[str, Any]
    assessment_evidence: dict[str, Any]
    assessment_method: str | None


@dataclass(frozen=True)
class ShadowEstimate:
    policy_id: str
    calibration_status: str
    observed_score: Decimal | None
    posterior_mean: Decimal | None
    posterior_sd: Decimal | None
    credible_interval_low: Decimal | None
    credible_interval_high: Decimal | None
    probability_above_threshold: Decimal | None
    mastery_threshold: Decimal
    evidence_freshness: Decimal
    effective_weight: Decimal
    no_evidence: bool
    low_estimated_competence: bool
    missing_metadata: bool
    uninterpreted_fractional: int
    interpreted_observations: int
    independent_cluster_count: int
    repeated_cluster_count: int
    unknown_cluster_count: int
    guess_status: str
    slip_status: str
    half_life_status: str
    prior_status: str
    rubric_model: str
    rubric_overdispersion: str | None
    readiness: str
    assumptions: dict[str, str]
    clusters: list[dict[str, Any]]
    uninterpreted: list[dict[str, Any]]


def shadow_policies() -> dict[str, ShadowPolicy]:
    common = dict(
        prior_alpha=Decimal("1"),
        prior_beta=Decimal("1"),
        evidence_half_life_days=Decimal("90"),
        assumed_slip=Decimal("0"),
        unknown_guess=Decimal("0"),
        diminishing_return=Decimal("0.5"),
        mastery_threshold=Decimal("0.8"),
        calibration_status="uncalibrated",
    )
    return {
        SHADOW_POLICY_V0: ShadowPolicy(
            policy_id=SHADOW_POLICY_V0,
            rubric_model=RUBRIC_QUASI_BINOMIAL,
            rubric_overdispersion=Decimal("0"),
            **common,
        ),
        SHADOW_POLICY_BINOMIAL: ShadowPolicy(
            policy_id=SHADOW_POLICY_BINOMIAL,
            rubric_model=RUBRIC_INDEPENDENT_BINOMIAL,
            rubric_overdispersion=Decimal("0"),
            **common,
        ),
        SHADOW_POLICY_BETA: ShadowPolicy(
            policy_id=SHADOW_POLICY_BETA,
            rubric_model=RUBRIC_BETA_BINOMIAL,
            rubric_overdispersion=Decimal("0.20"),
            **common,
        ),
    }


def resolve_shadow_policy(policy_id: str) -> ShadowPolicy:
    policies = shadow_policies()
    if policy_id not in policies:
        raise ValueError(f"unknown shadow estimation policy {policy_id}")
    return policies[policy_id]


def _q(value: float) -> Decimal:
    return Decimal(str(value)).quantize(Decimal("0.0001"))


def recency_weight(age_days: Decimal, half_life_days: Decimal) -> Decimal:
    if half_life_days <= 0:
        raise ValueError("half_life_days must be positive")
    if age_days < 0:
        age_days = Decimal("0")
    return Decimal(str(pow(2.0, float(-age_days / half_life_days))))


def _grid(n: int) -> list[float]:
    if n < 3:
        raise ValueError("grid_size must be at least 3")
    return [i / (n - 1) for i in range(n)]


def _beta_prior(grid: list[float], alpha: float, beta: float) -> list[float]:
    density = []
    for m in grid:
        if m <= 0.0 or m >= 1.0:
            if alpha == 1.0 and beta == 1.0:
                density.append(1.0)
            elif m <= 0.0:
                density.append(0.0 if alpha > 1.0 else 1.0)
            else:
                density.append(0.0 if beta > 1.0 else 1.0)
            continue
        density.append((m ** (alpha - 1.0)) * ((1.0 - m) ** (beta - 1.0)))
    return density


def binary_likelihood(correct: bool, mastery: float, guess: float, slip: float) -> float:
    p_correct = guess * (1.0 - mastery) + (1.0 - slip) * mastery
    p_correct = min(1.0, max(0.0, p_correct))
    return p_correct if correct else (1.0 - p_correct)


def _binomial(achieved: int, maximum: int, mastery: float, guess: float, slip: float) -> float:
    p_success = min(1.0 - 1e-12, max(1e-12, binary_likelihood(True, mastery, guess, slip)))
    return (p_success ** achieved) * ((1.0 - p_success) ** (maximum - achieved))


def _beta_binomial(
    achieved: int, maximum: int, mastery: float, guess: float, slip: float, overdispersion: float
) -> float:
    p_success = min(1.0 - 1e-12, max(1e-12, binary_likelihood(True, mastery, guess, slip)))
    alpha = p_success * (1.0 - overdispersion) / overdispersion
    beta = (1.0 - p_success) * (1.0 - overdispersion) / overdispersion
    log_pmf = (
        log(comb(maximum, achieved))
        + lgamma(achieved + alpha)
        + lgamma(maximum - achieved + beta)
        - lgamma(maximum + alpha + beta)
        - (lgamma(alpha) + lgamma(beta) - lgamma(alpha + beta))
    )
    return exp(log_pmf)


def rubric_likelihood(
    achieved: int,
    maximum: int,
    mastery: float,
    guess: float,
    slip: float,
    *,
    rubric_model: str,
    overdispersion: float,
) -> float:
    if maximum <= 0 or achieved < 0 or achieved > maximum:
        raise ValueError("invalid rubric counts")
    if rubric_model == RUBRIC_BETA_BINOMIAL:
        return _beta_binomial(achieved, maximum, mastery, guess, slip, overdispersion)
    binomial = _binomial(achieved, maximum, mastery, guess, slip)
    if rubric_model == RUBRIC_QUASI_BINOMIAL:
        return binomial ** (1.0 / maximum)
    return binomial


def _normalize(grid: list[float], density: list[float]) -> list[float]:
    width = grid[1] - grid[0]
    mass = sum(density) * width
    if mass <= 0.0:
        uniform = 1.0 / (len(grid) * width)
        return [uniform for _ in grid]
    return [value / mass for value in density]


def _mean_sd(grid: list[float], density: list[float]) -> tuple[float, float]:
    width = grid[1] - grid[0]
    mean = sum(m * p for m, p in zip(grid, density, strict=True)) * width
    second = sum((m * m) * p for m, p in zip(grid, density, strict=True)) * width
    return mean, sqrt(max(0.0, second - mean * mean))


def _cdf_points(grid: list[float], density: list[float]) -> list[float]:
    width = grid[1] - grid[0]
    cdf = [0.0]
    running = 0.0
    for i in range(1, len(grid)):
        running += 0.5 * (density[i - 1] + density[i]) * width
        cdf.append(min(1.0, running))
    if cdf[-1] > 0:
        cdf = [value / cdf[-1] for value in cdf]
    cdf[-1] = 1.0
    return cdf


def _quantile(grid: list[float], cdf: list[float], p: float) -> float:
    if p <= 0.0:
        return grid[0]
    if p >= 1.0:
        return grid[-1]
    for i in range(1, len(grid)):
        if cdf[i] >= p:
            span = cdf[i] - cdf[i - 1]
            if span <= 0.0:
                return grid[i]
            frac = (p - cdf[i - 1]) / span
            return grid[i - 1] + frac * (grid[i] - grid[i - 1])
    return grid[-1]


def _survival(grid: list[float], cdf: list[float], threshold: float) -> float:
    if threshold <= 0.0:
        return 1.0
    if threshold >= 1.0:
        return 0.0
    cdf_t = 0.0
    for i in range(1, len(grid)):
        if grid[i] >= threshold:
            span = grid[i] - grid[i - 1]
            frac = 0.0 if span == 0 else (threshold - grid[i - 1]) / span
            cdf_t = cdf[i - 1] + frac * (cdf[i] - cdf[i - 1])
            break
    return max(0.0, min(1.0, 1.0 - cdf_t))


def _filter_evidence(
    rows: list[ShadowEvidence],
    *,
    as_of_assessed: datetime | None,
    as_of_recorded: datetime | None,
) -> list[ShadowEvidence]:
    filtered = list(rows)
    if as_of_recorded is not None:
        filtered = [row for row in filtered if row.recorded_at <= as_of_recorded]
    if as_of_assessed is not None:
        filtered = [row for row in filtered if row.assessed_at <= as_of_assessed]
    points = [
        EvidencePoint(
            result_id=row.result_id,
            assessment_id=row.assessment_id,
            assessed_at=row.assessed_at,
            recorded_at=row.recorded_at,
            score=row.score,
            supersedes_result_id=row.supersedes_result_id,
        )
        for row in filtered
    ]
    active_ids = {point.result_id for point in active_evidence(points)}
    active = [row for row in filtered if row.result_id in active_ids]
    return sorted(
        active, key=lambda row: (row.assessed_at, str(row.assessment_id), str(row.result_id))
    )


def estimate_shadow(
    rows: list[ShadowEvidence],
    *,
    policy: ShadowPolicy,
    as_of: datetime,
    as_of_assessed: datetime | None = None,
    as_of_recorded: datetime | None = None,
) -> ShadowEstimate:
    ordered = _filter_evidence(
        rows, as_of_assessed=as_of_assessed, as_of_recorded=as_of_recorded
    )
    grid = _grid(policy.grid_size)
    density = _beta_prior(grid, float(policy.prior_alpha), float(policy.prior_beta))
    effective = 0.0
    latest_score: Decimal | None = None
    latest_recency = 0.0
    interpreted = 0
    uninterpreted_fractional = 0
    seen_clusters: dict[str, int] = {}
    unknown_seen = 0
    independent_clusters = 0
    repeated_clusters = 0
    unknown_clusters = 0
    missing_metadata = False
    last_guess_status = PROVENANCE_UNKNOWN
    last_slip_status = PROVENANCE_POLICY
    clusters: list[dict[str, Any]] = []
    uninterpreted: list[dict[str, Any]] = []

    for row in ordered:
        parsed = parse_observation(
            score=row.score,
            result_evidence=row.result_evidence,
            assessment_evidence=row.assessment_evidence,
            assessment_method=row.assessment_method,
            difficulty=row.difficulty,
            competence_level=row.competence_level,
            target_entity_id=row.target_entity_id,
            learning_item_id=row.learning_item_id,
            result_id=row.result_id,
        )
        if row.score is not None:
            latest_score = row.score
        age_days = Decimal(str((as_of - row.assessed_at).total_seconds() / 86400))
        recency = float(recency_weight(age_days, policy.evidence_half_life_days))
        latest_recency = recency
        guess, guess_status = _resolve_guess(parsed, policy)
        slip, slip_status = _resolve_slip(parsed, policy)
        last_guess_status = guess_status
        last_slip_status = slip_status
        if (
            parsed.guess.provenance == PROVENANCE_UNKNOWN
            or parsed.slip.provenance == PROVENANCE_UNKNOWN
            or parsed.cluster_status != CLUSTER_KNOWN
            or parsed.difficulty.provenance == PROVENANCE_UNKNOWN
        ):
            missing_metadata = True
        weight = recency
        cluster_token = parsed.cluster_key
        if parsed.cluster_status != CLUSTER_KNOWN:
            unknown_clusters += 1
            unknown_seen += 1
            if unknown_seen > 1:
                weight *= float(policy.diminishing_return)
                repeated_clusters += 1
            else:
                independent_clusters += 1
        else:
            seen_clusters[cluster_token or ""] = seen_clusters.get(cluster_token or "", 0) + 1
            if seen_clusters[cluster_token or ""] > 1:
                weight *= float(policy.diminishing_return)
                repeated_clusters += 1
            else:
                independent_clusters += 1
        clusters.append(
            {
                "result_id": str(row.result_id),
                "assessment_id": str(row.assessment_id),
                "cluster_key": parsed.cluster_key,
                "cluster_status": parsed.cluster_status,
                "question_key": parsed.question_key,
                "question_version": parsed.question_version,
                "observation_kind": parsed.observation_kind,
                "rubric_criteria": parsed.rubric_criteria,
                "guess": None if guess is None else str(guess),
                "guess_provenance": guess_status,
                "slip": str(slip),
                "slip_provenance": slip_status,
                "weight": str(_q(weight)),
            }
        )
        if parsed.observation_kind == KIND_UNSCORED or row.score is None:
            uninterpreted.append(
                {"result_id": str(row.result_id), "reason": "unscored"}
            )
            continue
        if parsed.observation_kind == KIND_FRACTIONAL or (
            parsed.observation_kind == KIND_RUBRIC
            and (parsed.rubric_achieved is None or parsed.rubric_max is None)
        ):
            uninterpreted_fractional += 1
            missing_metadata = True
            uninterpreted.append(
                {
                    "result_id": str(row.result_id),
                    "reason": "fractional_without_rubric_counts",
                    "score": str(row.score),
                }
            )
            continue
        updated = []
        if parsed.observation_kind == KIND_RUBRIC:
            for mastery, prior_density in zip(grid, density, strict=True):
                likelihood = rubric_likelihood(
                    parsed.rubric_achieved or 0,
                    parsed.rubric_max or 1,
                    mastery,
                    float(guess or 0),
                    float(slip),
                    rubric_model=policy.rubric_model,
                    overdispersion=float(policy.rubric_overdispersion),
                )
                updated.append(prior_density * (likelihood ** weight))
            density = updated
            effective += weight
            interpreted += 1
            continue
        if parsed.observation_kind in {KIND_BINARY, KIND_CONSTRUCTED} and row.score in {
            Decimal("0"),
            Decimal("1"),
            Decimal("0.0"),
            Decimal("1.0"),
        }:
            correct = row.score == Decimal("1") or row.score == Decimal("1.0")
            for mastery, prior_density in zip(grid, density, strict=True):
                likelihood = binary_likelihood(correct, mastery, float(guess or 0), float(slip))
                updated.append(prior_density * (likelihood ** weight))
            density = updated
            effective += weight
            interpreted += 1
            continue
        uninterpreted_fractional += 1
        uninterpreted.append(
            {
                "result_id": str(row.result_id),
                "reason": "unsupported_observation",
                "score": None if row.score is None else str(row.score),
            }
        )

    posterior = _normalize(grid, density)
    mean, sd = _mean_sd(grid, posterior)
    cdf = _cdf_points(grid, posterior)
    no_evidence = interpreted == 0 and latest_score is None
    no_interpreted = interpreted == 0
    low = (not no_interpreted) and _q(mean) < policy.mastery_threshold
    return ShadowEstimate(
        policy_id=policy.policy_id,
        calibration_status=policy.calibration_status,
        observed_score=latest_score,
        posterior_mean=None if no_interpreted else _q(mean),
        posterior_sd=_q(sd),
        credible_interval_low=_q(_quantile(grid, cdf, 0.025)),
        credible_interval_high=_q(_quantile(grid, cdf, 0.975)),
        probability_above_threshold=_q(_survival(grid, cdf, float(policy.mastery_threshold))),
        mastery_threshold=policy.mastery_threshold,
        evidence_freshness=_q(latest_recency if latest_score is not None else 0.0),
        effective_weight=_q(effective),
        no_evidence=no_evidence,
        low_estimated_competence=low,
        missing_metadata=missing_metadata or no_interpreted and latest_score is not None,
        uninterpreted_fractional=uninterpreted_fractional,
        interpreted_observations=interpreted,
        independent_cluster_count=independent_clusters,
        repeated_cluster_count=repeated_clusters,
        unknown_cluster_count=unknown_clusters,
        guess_status=last_guess_status,
        slip_status=last_slip_status,
        half_life_status=PROVENANCE_POLICY,
        prior_status=PROVENANCE_POLICY,
        rubric_model=policy.rubric_model,
        rubric_overdispersion=(
            str(policy.rubric_overdispersion)
            if policy.rubric_model == RUBRIC_BETA_BINOMIAL
            else None
        ),
        readiness="not_evaluated",
        assumptions={
            "prior": "Beta(1,1) policy assumption; uncalibrated",
            "half_life_days": f"{policy.evidence_half_life_days} policy assumption; uncalibrated",
            "unknown_guess": (
                f"{policy.unknown_guess} used only when guessing metadata is unknown; "
                "not a measured guessing rate"
            ),
            "slip": f"{policy.assumed_slip} policy assumption unless observation records slip",
            "rubric_model": policy.rubric_model,
            "temporal_discounting": "power likelihood; not a calibrated forgetting model",
            "difficulty": "recorded when present; unused until calibrated",
        },
        clusters=clusters,
        uninterpreted=uninterpreted,
    )


def _resolve_guess(parsed: ParsedObservation, policy: ShadowPolicy) -> tuple[Decimal, str]:
    if parsed.guess.value is not None:
        return parsed.guess.value, parsed.guess.provenance
    return policy.unknown_guess, PROVENANCE_UNKNOWN


def _resolve_slip(parsed: ParsedObservation, policy: ShadowPolicy) -> tuple[Decimal, str]:
    if parsed.slip.value is not None:
        return parsed.slip.value, parsed.slip.provenance
    return policy.assumed_slip, PROVENANCE_POLICY


def shadow_estimate_payload(estimate: ShadowEstimate) -> dict[str, Any]:
    return {
        "estimation_policy_version": estimate.policy_id,
        "authoritative": False,
        "calibration_status": estimate.calibration_status,
        "observed_score": None if estimate.observed_score is None else str(estimate.observed_score),
        "posterior_mean": None if estimate.posterior_mean is None else str(estimate.posterior_mean),
        "posterior_sd": None if estimate.posterior_sd is None else str(estimate.posterior_sd),
        "credible_interval_95": [
            None if estimate.credible_interval_low is None else str(estimate.credible_interval_low),
            None if estimate.credible_interval_high is None else str(estimate.credible_interval_high),
        ],
        "probability_above_threshold": (
            None
            if estimate.probability_above_threshold is None
            else str(estimate.probability_above_threshold)
        ),
        "mastery_threshold": str(estimate.mastery_threshold),
        "effective_weight": str(estimate.effective_weight),
        "evidence_freshness": str(estimate.evidence_freshness),
        "no_evidence": estimate.no_evidence,
        "low_estimated_competence": estimate.low_estimated_competence,
        "missing_metadata": estimate.missing_metadata,
        "uninterpreted_fractional": estimate.uninterpreted_fractional,
        "interpreted_observations": estimate.interpreted_observations,
        "independent_cluster_count": estimate.independent_cluster_count,
        "repeated_cluster_count": estimate.repeated_cluster_count,
        "unknown_cluster_count": estimate.unknown_cluster_count,
        "parameter_status": {
            "guess": estimate.guess_status,
            "slip": estimate.slip_status,
            "half_life": estimate.half_life_status,
            "prior": estimate.prior_status,
        },
        "rubric_model": estimate.rubric_model,
        "rubric_overdispersion": estimate.rubric_overdispersion,
        "readiness": estimate.readiness,
        "assumptions": estimate.assumptions,
        "clusters": estimate.clusters,
        "uninterpreted": estimate.uninterpreted,
    }


def ema_points_from_shadow(rows: list[ShadowEvidence]) -> list[EvidencePoint]:
    return [
        EvidencePoint(
            result_id=row.result_id,
            assessment_id=row.assessment_id,
            assessed_at=row.assessed_at,
            recorded_at=row.recorded_at,
            score=row.score,
            supersedes_result_id=row.supersedes_result_id,
        )
        for row in rows
    ]


def replay_authoritative(
    rows: list[ShadowEvidence],
    *,
    as_of_assessed: datetime | None,
    as_of_recorded: datetime | None,
) -> Decimal | None:
    return replay_mastery(
        ema_points_from_shadow(rows),
        as_of_assessed=as_of_assessed,
        as_of_recorded=as_of_recorded,
    )


def evaluation_timestamp(
    *,
    as_of_assessed: datetime | None,
    as_of_recorded: datetime | None,
    now: datetime | None = None,
) -> datetime:
    if as_of_assessed is not None:
        return as_of_assessed
    if as_of_recorded is not None:
        return as_of_recorded
    return now or datetime.now(UTC)


AUTHORITATIVE_POLICY = DEFAULT_MASTERY_POLICY
