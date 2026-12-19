# Learning contract, evidence, and metrics — release candidate

**Date:** 2026-12-19  
**Status:** RC prepared in workspace. **Production deploy NOT AUTHORIZED.**  
**Base revision:** `c49d486` plus uncommitted Learning exposure and this RC.  
**Surfaces preserved:** `MCP_TOOL_SURFACE=agent`, `HTTP_WRITE_SURFACE=legacy`. Clean-break remains unauthorized.

## Schema change — required, and why

Historical evaluation policy was already stored on `learning_assessment.evaluation_policy_version`.

Historical **mastery** policy was not. `learning_item.mastery_policy_version` is mutable. After an assessment is applied, `upsert_learning_item` can change the item policy. Retrieving “the current item policy” would therefore rewrite history. Assessment and result rows also did not snapshot the policy used when `mastery_after` was computed.

A schema change is required:

| Change | Purpose |
| --- | --- |
| `learning_assessment_result.mastery_policy_version` NOT NULL | Snapshot the mastery policy as applied to that result |
| `learning_assessment_result.mastery_policy_provenance` `captured\|backfilled` | Distinguishes apply-time capture from migration backfill |
| `learning_scope.curriculum_coverage` `partial\|complete`, default `partial` | Generic enrolled-scope vs complete-curriculum boundary |

Migration: `l1a2b3c4d5e6` → `m1c0d1e2f3a4` → `n1a2b3c4d5e6`.

Backfill for rows that already exist: copy the **current** item `mastery_policy_version` onto each result and mark `mastery_policy_provenance=backfilled`. The copied value is a best-effort reconstruction, not historical certainty. After this RC, new results record `provenance=captured`.

Existing scopes, including the imported Section 1.1 tree, become `curriculum_coverage=partial`. Completing every currently imported target cannot imply certification readiness.

## P0 — Mutation contract integrity

- All nine dedicated Learning mutation tools use `LearningMutationEnvelope` (`extra=forbid`, no `dry_run`).
- MCP schemas omit `dry_run` and keep `additionalProperties: false`.
- HTTP/MCP reject `dry_run` and unknown fields. Rejection persists no Learning mutation.
- Agent instructions distinguish `stage_changes` → `commit_changes` (and `dry_run` on tools that still advertise it) from Learning AUTO-commit writes.
- Generic mutation engine unchanged.

Nine mutation tools: `create_learning_scope`, `upsert_learning_scope_node`, `publish_learning_scope`, `clone_learning_scope_version`, `enroll_learning_scope`, `migrate_learning_enrollment`, `upsert_learning_item`, `record_learning_assessment`, `correct_learning_assessment_result`.

Idempotent retries of pre-RC plans still match fingerprints that included `dry_run`.

## P1 — Assessment evidence retrieval

New read: `get_learning_assessment` (HTTP `POST /v1/learning/assessments/get`).

- Learner authorization unchanged: admin, `learner:{id}`, or configured Learning delegate.
- Returns assessment evidence, evaluation policy version, and each result’s evidence plus snapshotted `mastery_policy_version`.
- Does not substitute the current LearningItem policy for the historical snapshot.
- `list_learning_assessments` remains a lightweight index (ids, actors, timestamps, method). No evidence payload.

Agent catalog after this RC: **48** tools / **17** Learning tools. Production remains **47 / 16** until an authorized deploy.

## P2 — Curriculum metrics

Weights are aggregated target weights from the enrolled scope (`duplicate_weight_mode` sum or max). Let \(W\) be the sum of those weights. Unknown mastery stays `NULL` on the item.

| Metric | Denominator | Rule | Null / empty |
| --- | --- | --- | --- |
| `assessment_coverage_ratio` | \(W\) | Weight of targets whose mastery is not NULL | \(W=0\) → `0` |
| `average_assessed_mastery` | Sum of assessed weights | Weight-averaged mastery of assessed targets only | No assessed target → `null` |
| `demonstrated_mastery_ratio` | \(W\) | Weight-averaged mastery; unassessed contribute 0 demonstrated credit | \(W=0\) → `0` |
| `scope_ready` | n/a | Every mandatory target in the enrolled scope meets its threshold | Missing / unknown / below threshold → false |
| `curriculum_ready` | n/a | `scope_ready` and `curriculum_coverage=complete` | Partial scopes stay false |
| `completion_ratio` | compatibility | Legacy threshold-aware completion | Prefer split metrics |
| `ready` | compatibility | Alias of `scope_ready`, not certification readiness | |

A learner who masters every target in a partial imported section is `scope_ready` for that section only. `curriculum_coverage` is generic and is not hardcoded to any named certification.

## Tests

```text
PYTHONPATH=.:src .venv/bin/pytest -q --tb=line
611 passed, 1 warning in 220.01s
```

Covered: nine Learning mutation contracts; unsupported-parameter rejection with no persisted mutation; assessment evidence round-trip; historical policy provenance; idempotent retries; legacy `dry_run` fingerprint match; cross-actor authorization; delegate read; empty / partial / complete assessment coverage; partial-scope vs complete-curriculum readiness; compatibility fields `completion_ratio` and `ready`.

## Production preservation (read-only)

No production deploy, migration, or Learning write was performed.

| Check | Observed |
| --- | --- |
| API health | `/health/ready` ok, migrations `l1a2b3c4d5e6` |
| Image | `satellite-atlas-synapse:local` @ `sha256:8da18f5a8a9030c2b96bc4b335eb81cd784da5483357320184cb901f79ebc6e5` |
| Production assessment `634953e6-544a-455e-bb97-9d45c14dcf29` | present (`interactive_architecture_scenario_with_followups`, evaluation `v1`) |
| Later production assessment `716e4860-68ef-457e-93d4-17dc35a029b9` | present (`pca_multiple_choice_scenarios_single_best_answer_with_free_text_reasoning`, evaluation `v1`) |
| Learning counts | 2 assessments, 4 results, 1 scope |
| New columns | absent (`mastery_policy_version` on results, `curriculum_coverage` on scopes) |
| Live agent catalog | 47 tools; `get_learning_assessment` absent |

## Not done

- Production deploy
- Production migration to `n1a2b3c4d5e6`
- Clean-break / Option B cutover
- Mastery-estimation model change (`docs/design-learning-mastery-estimation.md`)
