# Production baseline (read-only inventory)

Captured during Milestone I hardening. **No production changes were made** as
part of this note (aside from earlier accidental test coupling — see below).

## Running artifact

| Field | Value |
| --- | --- |
| Compose service | `atlas-synapse-api` |
| Image | `satellite-atlas-synapse:local` |
| Image created | `2026-12-01T14:16:49+01:00` |
| Container created | `2026-12-01T13:16:50Z` (approx.) |
| Embedded Git SHA | **Not present** in image env / labels |

## Code fingerprint

| Probe | Result |
| --- | --- |
| `services/batches.py` sha256 | `f43808c3…8205ea4` |
| Matches `fix/ontology-observations-reliability` @ `13fb600` | **Yes** (compact `assert_batch`) |
| Matches `main` @ `a1af2ead` | **No** |

Production is running **ahead of `main`**, on the ontology/KI fix line through
commit `13fb600` (*compact assert_batch responses under MCP tunnel budget*).

## Migration heads

| Lineage | Alembic head |
| --- | --- |
| Production **image** scripts | `f8a9b0c1d2e3` (KI clarification key) |
| `main` | `c2d3e4f5a6b7` (memory quality structural repair) |
| `feature/prepare-commit` / `next` code path | `d5e6f7a8b9c0` (execution_plan; revises `c2d3e4f5a6b7`) |

`main` does **not** include KI migrations
(`d4e5f6a7b8c9`, `e6f7a8b9c0d1`, `f8a9b0c1d2e3`). Those exist on
`fix/ontology-observations-reliability` and in the running image.

## Live database (compose Postgres)

At inventory time:

| Check | Observation |
| --- | --- |
| `alembic_version` | `d5e6f7a8b9c0` |
| `entity` count | `0` |
| `statement` count | `0` |
| `execution_plan` table | present |

This does **not** match the production image head (`f8a9b0c1d2e3`). Likely cause:
Milestone I pytest previously targeted this same database and ran
`alembic upgrade head` after a schema reset against the **main** migration
lineage. Treat the live DB as **divergent / possibly wiped**, not as a trusted
production baseline.

Backups under `/srv/satellite/backups/atlas-synapse/` (newest dump
`atlas_synapse-pre-obs-migrate-20261025T124424Z.dump`) may be needed before
Milestone M; restoration is **out of scope** here and must be an explicit ops
decision.

## Git refs (at inventory)

| Ref | Tip |
| --- | --- |
| `main` | `a1af2ead` — Merge PR #17 memory-quality-v1 (2026-10-08) |
| `next` | `c250dc7` — docs lock U1/U4 + KI reconcile |
| `feature/prepare-commit` | Milestone I implementation |
| `fix/ontology-observations-reliability` | `13fb600` — matches running image code |
| `wip/ontology-observations-reliability-stash` | `bd33e32` — preserved stash commit |

## Implications

1. Do **not** assume `main == production`.
2. Cutover (Milestone M) must reconcile: running image (`13fb600` + KI schema),
   `next` prepare/commit line, and any restored DB dump.
3. Integration tests now default to database `semantic_memory_test` to avoid
   further mutating the compose `semantic_memory` database.
4. Preserve `wip/ontology-observations-reliability-stash`; do not merge blindly
   into `next`.
