# Mutation contract RC — freeze and clone validation

**Date:** 2026-12-19  
**Production deployment:** **NO-GO** until explicit owner authorization  
**Compatibility mode:** `MCP_TOOL_SURFACE=agent`, `HTTP_WRITE_SURFACE=legacy`, catalogue **48**  
**Independent of Statistics and mastery estimation.**

## Freeze candidate

| Item | Result |
| --- | --- |
| Base revision | `20404b5` / alembic `n1a2b3c4d5e6` |
| Full pytest on this RC tree | **623 passed** |
| Surfaces | agent catalogue remains 48; no Statistics tools |
| Alembic | unchanged `n1a2b3c4d5e6` |

## What this RC contains

- Honour `dry_run` on TimeEvent upsert/delete
- `stage_changes` `dry_run=true` stages a durable READY plan and does not persist knowledge
- `dry_run=true` with `commit_policy=auto` is rejected
- `commit_changes` and `acknowledge_notifications` reject `dry_run`
- TimeEvent order `start_at ASC, id ASC`
- Offset pagination documented as deterministic only on an unchanged dataset
- Cursor pagination via `after_start_at` + `after_id`
- Optional IANA timezone for year/month/day civil bounds, including DST 23/25-hour days
- Regression tests for exposed mutation persistence-control parameters

## Fresh production backup

| Item | Value |
| --- | --- |
| Directory | `/srv/satellite/backups/atlas-synapse/independent-rc-20261219T181935Z/` |
| Dump SHA-256 | `186d08fc038dd58bfa5b2154852e564624809722df36a9286b0177357903aab9` |
| Live alembic | `n1a2b3c4d5e6` |
| Live counts | 1470 entities / 6230 statements / 4 TimeEvents |

## Clone validation

Clone: `atlas_synapse_mutation_rc_clone`. No schema migrate. Read-only TimeEvent list.

| Check | Result |
| --- | --- |
| Four production TimeEvents | preserved, chronological |
| Cursor page walk | reconstructed the same four ids |
| Knowledge / Learning / TimeEvent hashes | unchanged after reads |
| Production TimeEvents written | none |

## Production after validation

Alembic still `n1a2b3c4d5e6`. Counts unchanged. ChatGPT capabilities unchanged. No deploy, restart, or connector refresh.

## Recommendation

| Gate | Decision |
| --- | --- |
| Clone validation | **GO for owner review** |
| Production deployment | **NO-GO** |
| Clean-break / Option B | **NO-GO** |

Stop at this approval gate.
