# Cumulative Statistics RC — freeze and clone validation

**Date:** 2026-12-19  
**Production deployment:** **NO-GO** until explicit owner authorization of this cumulative release  
**Compatibility mode:** production remains `MCP_TOOL_SURFACE=agent`, `HTTP_WRITE_SURFACE=legacy`, catalogue **48**  
**Contains:** accepted Learning contract, mutation-contract remediation, Statistics Service  
**Excludes:** mastery simulation, clean-break / Option B

The independent Statistics RC `2596840` must not be deployed after mutation remediation `0868057`. Both originated from `20404b5`. This cumulative RC is the candidate that can follow the deployed mutation baseline.

## Freeze candidate

| Item | Result |
| --- | --- |
| Mutation parent | `08680575ecb583eb5ba7e23449c80aaedda93f6f` / `rc-mutation-contract-2026-12-19` |
| Statistics source | `25968409f4d7f24271a80d828efd031b6ce65abe` |
| Integration parent | `2261959` cherry-pick of Statistics onto mutation |
| Frozen commit | recorded by annotated tag `rc-statistics-cumulative-2026-12-19` |
| Full pytest on the cumulative tree | **637 passed** |
| Alembic head | `p1a2b3c4d5e6` |
| Agent catalogue in this tree | **51** after a future authorized deploy |
| Production catalogue during this validation | **48**; Statistics absent |

## Fresh production clone

Clone input is a live dump of the mutation-remediated production database.

| Item | Value |
| --- | --- |
| Directory | `/srv/satellite/backups/atlas-synapse/mutation-live-20261219T183043Z/` |
| Dump SHA-256 | `95b41bbce3f896b3682a74dac3885da8743d8fff7589ff32ff1f52fa8875c683` |
| Live alembic | `n1a2b3c4d5e6` |
| Live counts | 1470 entities / 6230 statements / 4 TimeEvents / 2 assessments / 4 results / 43 items / 115 plans |

The four extra execution plans are the mutation-deploy acceptance previews. They are operational control-plane rows, not knowledge.

## Clone migration

Clone: `atlas_synapse_statistics_cumulative_clone`. Upgrade `n1` → `o1` → `p1`.

| Check | Result |
| --- | --- |
| Knowledge / Learning / TimeEvent hashes | PASS unchanged |
| Four production TimeEvents | preserved, chronological |
| Cursor walk | reconstructed the same four ids |
| TimeEvent `dry_run=true` | preview; TimeEvent count remained 4 |
| `commit_changes` `dry_run=true` | rejected |
| ChatGPT capabilities after grant | defaults plus the three statistics capabilities |
| Default actor with only knowledge caps | rejected |
| Actor-level usage breakdown for ChatGPT | rejected; admin required |
| Reconciliation | PASS |
| Agent catalogue | 51; mutation and Learning tools present; `get_entity` absent |

## Latency on the warmed clone

40 timed calls after one warmup. Clone size: 1470 entities / 6230 statements. These are clone measurements, not production SLOs.

| Request | min | p50 | p95 | max | mean |
| --- | ---: | ---: | ---: | ---: | ---: |
| One metric `knowledge.entity.total` | 1.268 | 1.704 | 4.109 | 5.856 | **1.920 ms** |
| One metric `knowledge.graph.isolated_entities` | 9.151 | 10.652 | 15.538 | 24.156 | **11.687 ms** |
| Knowledge overview | 27.191 | 31.146 | 45.837 | 48.384 | **33.198 ms** |
| Full authorized overview | 28.546 | 35.226 | 53.341 | 59.571 | **38.362 ms** |
| Telemetry write (`outcome=success`) | 4.134 | 4.594 | 12.056 | 64.010 | **8.706 ms** |

A first post-migrate overview pass on a cold clone was slower and is not used as the acceptance figure. The warmed figures remain consistent with the previously accepted independent Statistics optimization. No cache or extra infrastructure is proposed.

## Retention

Maintenance rebuilt 1 day and deleted 0 raw rows inside retention. A second pass deleted no additional raw rows.

## Rollback drill

Rollback target is the **mutation-remediated production baseline**, not the original Learning-only baseline.

| Step | Result |
| --- | --- |
| Restore clone from the mutation-live dump | alembic `n1a2b3c4d5e6` |
| Hashes | PASS match pre-migrate mutation baseline |
| ChatGPT capabilities | defaults only; statistics grants absent |
| Usage telemetry tables | absent |
| Re-upgrade to `p1a2b3c4d5e6` | PASS; hashes still match |

## Production after validation

Alembic still `n1a2b3c4d5e6`. Counts unchanged. ChatGPT capabilities unchanged. Production image remains the mutation RC. No Statistics migrate, restart, or connector refresh.

## Recommendation

| Gate | Decision |
| --- | --- |
| Cumulative clone validation | **GO for owner review** |
| Production deployment | **NO-GO** until final cumulative release approval |
| Independent Statistics tag `rc-statistics-2026-12-19` | **do not deploy** after mutation remediation |
| Clean-break / Option B | **NO-GO** |

Stop at this approval gate.
