# WIP review — `fix/ontology-observations-reliability` stash

Reviewed before Milestone I. Originally `stash@{0}`
(`wip before next branch docs` on `fix/ontology-observations-reliability`).

**Preserved as branch** `wip/ontology-observations-reliability-stash` @ `bd33e32`
(recoverable commit; stash dropped after branch creation).

## Contents (summary)

| Area | Nature | Recommendation |
| --- | --- | --- |
| Knowledge ingestion service/repo + continuation/resolution tweaks | Milestone H Phase F hardening (locks, document entity, effect fingerprints) | **Hold** — apply when implementing H **on top of** Milestone I engine, not before |
| Untracked `knowledge_commit/` + `tests/test_knowledge_commit.py` | Effect executor / recipes (in stash include-untracked) | **Hold** — subsumed/replaced by prepare/commit applicator; salvage fingerprints/recipes ideas later |
| `scripts/migrate_typed_observations.py` + observation-migration docs | Safer description cleanup via explicit manifest | **Separate ops PR to `main`** if still needed; not a mutation-engine dependency |
| Small exception / resolution schema moves | Support for above | Travel with whichever stream uses them |

## Decision for Milestone I

- Do **not** blindly apply this stash onto `next` / `feature/prepare-commit`.
- Do **not** drop the stash; keep it on the fix branch / stash list until H and
  observation cleanup are deliberately integrated.
- Start Milestone I from clean `next` docs + `main` code baseline.

## Note

Production may already run commits ahead of `main` (e.g. compact `assert_batch`
on the fix branch). Cutover (Milestone M) must reconcile `main`/`next` with
whatever is live; that is outside Milestone I.
