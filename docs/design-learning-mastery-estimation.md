# Design proposal — Learning mastery estimation

**Status:** proposal only. **Not part of the current Learning contract RC.**  
**Date:** 2026-12-19  
**Depends on:** reliable assessment persistence, evidence retrieval, and historical provenance from the contract RC.

This milestone must stay independently deployable from mastery-model work. The current production estimator remains `v1_ema_replay` / item policy `pca-mastery-v1`.

## Why this is a separate milestone

Production evidence already shows the methodological limit of the current estimator: a single scored result of `1.0000` materializes `current_mastery = 1.0000`. Observed performance on one item is being stored as if it were certain mastery.

The contract RC does not change that estimator. It makes the evidence, policy versions, and readiness metrics trustworthy enough to support a later model change.

## Distinctions the architecture must keep

| Concept | Meaning |
| --- | --- |
| Observed assessment performance | The recorded `score` and evidence for one result |
| Estimated mastery | A model output over historical evidence |
| Confidence in the estimate | Uncertainty, not a second name for mastery |
| Evidence freshness and retention | How current the evidence is for *present* knowledge |
| Readiness | Scope/curriculum policy over estimates, coverage, and thresholds |

Declining freshness must not automatically rewrite demonstrated historical performance as knowledge loss. Freshness can lower confidence and trigger reassessment while leaving the last demonstrated score intact.

## Capability inventory — what already exists

Inspected in the Learning domain before proposing schema changes.

| Capability | Current state |
| --- | --- |
| Observed performance | `learning_assessment_result.score` in `[0,1]` |
| Assessment session evidence | `learning_assessment.evidence` JSONB |
| Result evidence | `learning_assessment_result.evidence` JSONB |
| Evaluation time | `learning_assessment.assessed_at` (immutable; no update API) |
| Recording time | `learning_assessment.recorded_at` (immutable; no update API) |
| Separate `answered_at` | **Absent.** Learning uses `assessed_at`. Other domains have `answered_at` for clarifications, not assessments. |
| Historical replay as of a date | `get_learning_mastery_as_of` with `as_of_assessed` (retrospective) and `as_of_recorded` (as-known-at) |
| Recalculation without rewriting assessments | `replay_mastery` rebuilds from active evidence; corrections append superseding results |
| Versioned mastery policy | `learning_item.mastery_policy_version`; contract RC also snapshots it on each result |
| Versioned evaluation policy | `learning_assessment.evaluation_policy_version` |
| Backfill vs capture | Contract RC `mastery_policy_provenance` = `captured` \| `backfilled` |
| Difficulty / cognitive level | Columns exist (`difficulty`, `competence_level`); production rows are currently NULL |
| Recording-time estimate | `mastery_after` |
| Materialized current estimate | `learning_item.current_mastery`; NULL means unknown, not zero |
| Review scheduling field | `next_review_at` exists; production values are NULL; no uncertainty-based recommender |
| Readiness | Calculated `scope_ready` / `curriculum_ready`; not stored as mastery |
| Guessing probability | **Absent** |
| Evidence independence | **Absent** as a model; corrections only suppress superseded results |
| Confidence / posterior variance | **Absent** |
| Effective evidence weight | **Absent** |
| Temporal half-life | **Absent** |

No schema change is required to *start* a design discussion. A later estimator milestone will likely need new stored fields for confidence, effective weight, and estimation-policy version. Those should be added only after the model is chosen.

## Current estimator (`v1_ema_replay`)

Active scored results are ordered by `assessed_at`. The first score becomes mastery. Each later score updates:

\[
m \leftarrow \mathrm{clamp}(0,1,\ \alpha s + (1-\alpha)m),\quad \alpha=0.5
\]

This is transparent and order-independent for a fixed evidence set. It treats a single correct multiple-choice result as mastery `1.0`, ignores difficulty, guessing, independence, and time, and reports no confidence.

## Candidate models

### 1. Time-weighted Bayesian evidence accumulation

Candidate temporal weight discussed with the owner:

\[
w = 2^{-\mathrm{assessment\_age\_days}/\mathrm{evidence\_half\_life\_days}}
\]

Use the weight when estimating **current** knowledge. Do not apply it to rewrite the historical score or to claim that the learner has lost previously demonstrated competence.

A transparent binary/Beta or logistic update can incorporate:

- score / correctness
- difficulty
- guessing probability (especially multiple choice)
- evidence quality
- independence / diminishing returns for near-duplicate items
- recency weight for the current estimate
- a separate confidence / effective sample size

Half-life and guessing parameters must be named, versioned, and justified. They must not be silent production constants.

### 2. Bayesian Knowledge Tracing (BKT)

BKT is a familiar student-model with learn/forget/slip/guess parameters. Classic BKT includes a forget parameter that *does* treat time/practice as knowledge loss. That conflicts with the requirement that declining freshness must not automatically imply demonstrated knowledge loss. BKT can be retained as a comparison model if forget is disabled or separated from freshness/confidence, but it is a weaker default for this product rule.

### 3. Item Response Theory (IRT)

IRT needs a calibrated item bank (difficulty, discrimination, guessing). AtlasSynapse currently stores optional free-text `difficulty` and has no item calibration set. IRT is the wrong first production model until items are stable and calibrated. It remains a later option for high-stakes exam banks.

## Preferred direction

Prefer a **transparent, versioned, time-weighted Bayesian accumulator** over BKT-with-forgetting and over uncalibrated IRT.

Minimum outputs of a future estimator:

- `observed_score` (immutable evidence)
- `estimated_mastery`
- `confidence` or equivalent uncertainty
- `evidence_freshness` / effective weight
- `estimation_policy_version`
- reassessment recommendation from uncertainty + freshness, not from freshness alone

Replay must remain a pure function of historical assessments plus a named policy. Original assessments stay append-only.

`assessed_at` already records evaluation time. Add `answered_at` only if evaluation time and answer time can diverge; otherwise keep one immutable event time and document the mapping.

## Parameters

Do not ship arbitrary half-life, guess, or slip values. Any production parameter set needs:

- a policy version id
- published defaults and rationale
- replay fixtures
- separation of current estimate vs historical as-of estimate

Until that exists, keep `v1_ema_replay` and treat `current_mastery=1.0` after one correct item as a known limitation, not as certification evidence.

## Out of scope for the contract RC

- Changing `replay_mastery`
- Writing confidence or freshness into production rows
- Changing readiness thresholds
- Recalculating existing `current_mastery` values

The contract RC only needs to persist evidence, retrieve it, and preserve historical policy provenance so this estimator work can be done later without rewriting the past.
