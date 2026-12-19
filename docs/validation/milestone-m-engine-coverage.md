# Engine coverage vs legacy write inventory

**Date:** 2026-12-19  
**Branch:** `feature/learning`  
**Regression:** `569 passed`  
**M4:** NOT AUTHORIZED  
**Prod MCP refresh:** NOT AUTHORIZED ([owner decisions 2026-12-18c](milestone-m-owner-decisions-2026-12-18c.md))

Inventory source: [milestone-m-option-b-inventory.md](milestone-m-option-b-inventory.md).

## Legend

| Verdict | Meaning |
| --- | --- |
| EQUIV | prepare/commit covers semantics with parity tests |
| PARTIAL | plan path exists; gaps vs MutationRunner remain |
| MISSING | no governed plan op / intent yet |
| OUT | operational / non-semantic; not required on prepare/commit |
| LEGACY-KEPT | still advertised on agent MCP; do not remove yet |

## Coverage matrix

| Legacy write / concern | Prepare/commit status | Notes |
| --- | --- | --- |
| `create_entity` | EQUIV core | Plan op; identity resolve before READY |
| `assert_statement` | EQUIV core | Nested EntityInput resolved at prepare; ambiguous → BLOCKED; clarification resumes as a new plan |
| `assert_batch` | EQUIV core | Bridge maps nested EntityInput onto prepare; AMBIGUOUS_ENTITY blockers project to the legacy `ambiguous` / CLARIFY bucket |
| `correct_statement` / supersede | EQUIV core | `SUPERSEDE_STATEMENT` + `PlanSupersedeIntent`; FOR UPDATE race → STALE |
| `retract_statement` | EQUIV core | `RETRACT_STATEMENT`; idempotent; history preserved |
| `repair_supersession_integrity` | EQUIV core | `REPAIR_SUPERSESSION_INTEGRITY` freezes edge at prepare; commit applies only |
| `ensure_source` / `ingest_source_content` | EQUIV core | Plan ops; catalog_import uses them end-to-end |
| Evidence / provenance links | EQUIV core | `ADD_EVIDENCE` / ensure / ingest plan ops; evidence does not grant authority |
| `propose_class` / `propose_predicate` | OUT (draft workflow) | Owner: draft-review; not commit apply |
| `challenge_ontology_review` / clarification answers | OUT (draft workflow) | Resume via new prepare |
| `apply_ontology_proposal` | EQUIV core | `APPLY_ONTOLOGY_PROPOSAL` + `ontology_applies` intent; ONTOLOGY_APPLY cap; legacy MCP tool still present |
| merge_entity / add_alias | EQUIV core | Unsafe Learning/TimeEvent/source/assessment/external-ref rewrites rejected; ULKM statement rewrite remains ADR-007 |
| Conflicts resolve/dismiss | OUT (operational) | Status-only review; knowledge fixes via prepare/commit; statements unchanged |
| MQ repair | EQUIV core | Diagnostics operational; supersession repair is plan-governed |
| Feedback report/status | OUT | Knowledge fixes → prepare/commit |
| Notifications ack / actor ensure | OUT | Allowed |
| Learning apply | EQUIV | Already plan-governed |
| TimeEvents upsert/delete | EQUIV | Already plan-governed |
| `stage_changes` / `commit_changes` | EQUIV surface in workspace | Present in code; **absent on stale prod MCP image** |
| B7 source-update contract | EQUIV (provisional) | Ordinary path cannot strip exclusive ownership; registry self-grant blocked; creator revocable via allow-list |
| `operation_log` on plan commit | EQUIV | Same txn as terminal plan status; SUCCESS only when COMMITTED |
| Concurrent supersede race | EQUIV | Lock + STALE |
| Dry-run / preview | EQUIV | Prepare is preflight; `ExecutionPlanView.preview` inspects the READY plan; assert_batch dry-run uses prepare |
| Per-op capability checks (e.g. ONTOLOGY_APPLY) | EQUIV | Prepare, READY freeze, and commit recheck; knowledge.write does not grant ontology.apply |

## PlanOpType inventory (engine)

| Op | Status |
| --- | --- |
| `create_entity` | Landed |
| `assert_statement` | Landed (+ assert parity) |
| `supersede_statement` | Landed |
| `retract_statement` | Landed |
| `upsert_time_event` | Landed |
| `delete_time_event` | Landed |
| `learning_apply` | Landed |
| `apply_ontology_proposal` | Landed |
| `ensure_source` / `ingest_source_content` / `add_evidence` | Landed |
| `merge_entity` / `add_entity_alias` | Landed |
| `repair_supersession_integrity` | Landed |

## MCP consumer posture

| Surface | Posture |
| --- | --- |
| Workspace `AGENT_TOOL_NAMES` | 31 tools including stage/commit **and** legacy writes |
| Running production ChatGPT MCP | Stale image (~22 tools); no stage/commit |
| Isolated canary (`docker-compose.mcp-canary.yml`) | Authorized path to validate discovery + invocation on clone DB |
| Legacy tool removal | **Blocked** until canary + parity + explicit owner GO for live refresh |

## Next Phase 1 items (priority)

1. ~~Identity merge/alias~~ — landed (`MERGE_ENTITY` / `ADD_ENTITY_ALIAS`)  
2. ~~Harden catalog_import to use provenance plan ops~~ — landed  
3. ~~Refuse ordinary supersede of exclusively managed statements~~ — landed  
4. ~~Conflicts classification~~ — dismiss/status-only resolve operational  
5. ~~MQ repair~~ — landed (`REPAIR_SUPERSESSION_INTEGRITY`)  
6. ~~Nested EntityInput / clarification~~ — landed  
7. ~~Full regression vs legacy write inventory~~ — 560 passed; comparison in [milestone-m-option-b-inventory.md](milestone-m-option-b-inventory.md)  
8. Dry-run / preview completeness (PARTIAL)  
9. Per-op capability checks at commit (MISSING)  

Remaining inventoried **mutation** gaps from owner 2026-12-19b are implemented. Legacy tools stay until consumer migration.
