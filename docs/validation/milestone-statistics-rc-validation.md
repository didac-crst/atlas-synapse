# Statistics Service RC — freeze and clone validation

**Date:** 2026-12-19  
**Production deployment:** **NO-GO** until explicit owner authorization  
**Compatibility mode:** production remains `MCP_TOOL_SURFACE=agent`, `HTTP_WRITE_SURFACE=legacy`, catalogue **48**  
**Independent of mutation remediation and mastery estimation.**

## Freeze candidate

| Item | Result |
| --- | --- |
| Base revision | `20404b5` / alembic `n1a2b3c4d5e6` |
| RC alembic head | `p1a2b3c4d5e6` |
| Full pytest on this RC tree | **625 passed** |
| Surfaces | agent 51 tools after a future authorized deploy; production remains 48 |
| Mutation / TimeEvents remediations | **excluded** |
| Mastery simulation | **excluded** |

## Metric selection

`get_statistics` now computes only the requested scalars. A single `knowledge.entity.total` request no longer evaluates the graph isolation query or the usage catalogue.

## Fresh production backup

| Item | Value |
| --- | --- |
| Directory | `/srv/satellite/backups/atlas-synapse/independent-rc-20261219T181935Z/` |
| Dump | `atlas_synapse-20261219T181935Z.dump` |
| Dump SHA-256 | `186d08fc038dd58bfa5b2154852e564624809722df36a9286b0177357903aab9` |
| Live alembic at dump | `n1a2b3c4d5e6` |
| Live counts | 1470 entities / 6230 statements / 4 TimeEvents / 2 assessments / 4 results / 43 items |

## Clone migration

Clone: `atlas_synapse_statistics_rc_clone`. Upgrade `n1` → `o1` → `p1`.

| Check | Result |
| --- | --- |
| Entity hash | PASS unchanged `bbf1c7bf0e6ada0d94b94c6edfac9fc7` |
| Statement hash | PASS unchanged `4c475149c2ce1cbc7314b835eaa6556d` |
| TimeEvent hash | PASS unchanged `8faefb0fb96238daf6faa1517fb812b6` |
| Learning hashes | PASS unchanged |
| ChatGPT capabilities after grant | defaults plus the three statistics capabilities |
| Default actor with only knowledge caps | rejected |
| Actor-level usage breakdown for ChatGPT | rejected; admin required |
| Reconciliation | PASS |
| Agent catalogue | 51; `get_entity` absent |

## Latency distributions on the clone

40 timed calls after one warmup. Clone size: 1470 entities / 6230 statements.

| Request | min | p50 | p95 | max | mean |
| --- | ---: | ---: | ---: | ---: | ---: |
| One metric `knowledge.entity.total` | 1.090 | 1.252 | 2.245 | 2.508 | **1.409 ms** |
| One metric `knowledge.graph.isolated_entities` | 8.683 | 9.055 | 12.227 | 13.111 | **9.583 ms** |
| Knowledge overview | 24.869 | 26.671 | 52.554 | 73.532 | **31.012 ms** |
| Full authorized overview | 27.969 | 30.148 | 34.557 | 35.227 | **30.908 ms** |
| Telemetry write | 2.912 | 3.275 | 4.551 | 9.896 | **3.534 ms** |

The previous mixed-workspace clone average of about 390 ms came from computing the entire scalar catalogue on every request. Telemetry remains a few milliseconds and best-effort.

## Explicit entity access

`get_relevant_context` records only a caller-supplied `entity_id`. Query-only or statement-only context does not record an automatically expanded focus entity. Neighborhood identities are not recorded.

## Retention and aggregation

Maintenance rebuilds daily aggregates, then deletes expired raw UTC days. Isolated tests cover retry classification, interrupted aggregate deletion followed by rebuild, and a second maintenance pass that deletes no additional raw rows. Clone maintenance rebuilt 1 day and deleted 0 raw rows inside retention.

## Rollback drill

| Step | Result |
| --- | --- |
| Restore clone from the fresh dump | alembic `n1a2b3c4d5e6` |
| Hashes | PASS match pre-migrate |
| ChatGPT capabilities | defaults only |
| Re-upgrade to `p1a2b3c4d5e6` | PASS; hashes still match |

## Production after validation

Alembic still `n1a2b3c4d5e6`. Counts 1470 / 6230 / 4 TimeEvents. ChatGPT capabilities unchanged. No deploy.

## Recommendation

| Gate | Decision |
| --- | --- |
| Clone validation | **GO for owner review** |
| Production deployment | **NO-GO** |
| Live MCP connector refresh | **NO-GO** |

Stop at this approval gate.
