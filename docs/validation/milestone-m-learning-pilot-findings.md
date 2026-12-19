# Learning pilot findings — dry-run, evidence, metrics

**Date:** 2026-12-19  
**Production assessment:** `634953e6-544a-455e-bb97-9d45c14dcf29`  
**Action taken:** investigation only. No production mutation, no deploy.

## 1. dry_run contract violation — confirmed

The live `record_learning_assessment` schema advertises `dry_run` with the
standard MutationEnvelope description: persist no knowledge writes.

`LearningService.record_assessment` never reads `request.dry_run`. It always
calls `submit_prepared(..., CommitPolicy.AUTO)`.

The stored plan `a84fedb2-9984-484a-a8b5-d8e85eb2da96` is `committed` / `auto`.
Recomputed request fingerprint
`234eb992cadf52a3b214c9fc45c46c5d3ff2899701bd84838826fcf1051a9a23`
matches the reconstructed payload with **`dry_run=true`**. The same payload
with `dry_run=false` does not match.

All nine Learning mutation tools inherit and advertise `dry_run`. Agent
instructions also say “prefer dry_run=true to preview.”

`stage_changes` uses `commit_policy=explicit` by default and is a separate
prepare path. This finding does not require changing that engine.

## 2. Assessment evidence — persisted, not retrievable

The complete evidence **was persisted**:

- Assessment JSON: scenario, three questions, three answers, evaluation
  rationale (including gaps), source URLs, enrollment/scope ids
- Result JSON: rubric, achieved 5, max 8
- Score `0.6250`, mastery `0.6250`, item policy `pca-mastery-v1`

`list_learning_assessments` returns only ids, actors, timestamps, and method.
There is no `get_learning_assessment` tool. Future tutors cannot recover the
reasoning trail through MCP.

## 3. Curriculum metrics

Live `get_curriculum_progress` returned `completion_ratio=0.01453…` (1.45%)
and `ready=false`.

Current state:

- 43 equally weighted mandatory targets, all `required_mastery` null
- 1 assessed item at 0.625; **42 items still `current_mastery=NULL`**
- Unknown mastery is preserved on items
- `completion_ratio` treats unknown as contributing 0 demonstrated credit and
  awards partial credit when no threshold is set

The policy already separates item-level unknown (`NULL`) from readiness
(`ready=false` if mandatory mastery is missing). It does **not** expose
coverage or average assessed mastery. `completion_ratio` therefore reads as
overall progress while mixing coverage and demonstrated mastery.

## Recommended order

1. Evidence retrieval (`get_learning_assessment`)
2. Reject unsupported Learning `dry_run`
3. Split curriculum metrics

Do not modify or duplicate the existing production assessment.
