# Milestone M remediation — Option B (clean break)

**Status:** IN PROGRESS — Phase 0 inventory done; Phase 1.1 bridge parity started  
**M4:** NOT AUTHORIZED  
**Owner decision:** [milestone-m-owner-decisions-2026-12-18.md](milestone-m-owner-decisions-2026-12-18.md)  
**Inventory:** [milestone-m-option-b-inventory.md](milestone-m-option-b-inventory.md)

## Goal

One universal mutation lifecycle. No independently authorized `MutationRunner` write engine. No legacy write MCP/HTTP surfaces once consumers are migrated.

`MutationRunner` today mixes three concerns: idempotency reservation, operation_log audit, and **authorizing execution**. Option B keeps audit/idempotency ideas where needed **inside** prepare/commit, and removes MutationRunner as a public write gateway.

## Current agent write surface (`AGENT_TOOL_NAMES`)

Legacy MutationRunner tools still advertised to assistants (must leave after Option B):

`assert_statement`, `assert_batch`, `correct_statement`, `retract_statement`,
`repair_supersession_integrity`, `ensure_source`, `ingest_source_content`,
`propose_class`, `propose_predicate`, `apply_ontology_proposal`,
`answer_identity_clarification`, `answer_semantic_clarification`,
`challenge_ontology_review`

Already on prepare/commit path: `stage_changes`, `commit_changes`,
`upsert_time_event`, `delete_time_event` (+ Learning tools on advanced/other surfaces).

## Target consumer surface (post cutover)

| Allowed write tools | Purpose |
| --- | --- |
| `stage_changes` / HTTP prepare | Constructed multi-op prepare (entities, statements, corrections, ontology, provenance as covered) |
| `commit_changes` / HTTP commit | Explicit commit |
| Learning MCP/HTTP | Already prepare/commit via `LEARNING_APPLY` |
| TimeEvents MCP/HTTP | Already prepare/commit |
| Notification acknowledge | Operational inbox (not semantic mutation) |
| Actor ensure (admin) | Bootstrap (not semantic mutation) |

| Removed after migration | Replacement |
| --- | --- |
| `create_entity`, `assert_statement`, supersede/correct/retract | `stage_changes` intents (+ correction intents) |
| `merge_entity`, `add_entity_alias` | Plan ops / constructed intents |
| `assert_batch` | `stage_changes` (AUTO or explicit) — drop bridge+fallback |
| Ontology propose/apply write tools | Plan-governed ontology ops (propose may remain draft-only; apply via plan) |
| Provenance ensure/ingest/evidence that mutate governed links | Plan ops |
| Feedback / conflict resolve / MQ repair governed writes | Plan ops or explicit out-of-scope classification |
| Clarification answer tools | Prepare-time blockers + resume via new plan / stage_changes |

## Phases

### Phase 0 — Inventory (this gate)

- Complete tool/endpoint → mechanism map  
- Consumer map (in-repo tests/scripts/skills; external assistants)  
- Coverage gap vs `PlanOpType` (`create_entity`, `assert_statement`, `upsert/delete_time_event`, `learning_apply` only today)

### Phase 1 progress

| Step | Status |
| --- | --- |
| 1.1 Assertion parity (domain/range/value-kind; **cardinality-ONE blocks before READY**; final-state excludes same-plan supersede/retract; UTC; object_json/confidence; `time_events` idempotency; MQ **not** inside commit apply) | **Landed** |
| 1.2 operation_log on plan commit/auto-commit | **Landed** — same txn as terminal status; SUCCESS only when COMMITTED (dry_run/preview + per-op caps still pending) |
| 1.3 supersede/retract plan ops (`SUPERSEDE_STATEMENT`, `RETRACT_STATEMENT`) | **Landed** — race-safe FOR UPDATE → STALE; retract idempotent; legacy MCP tools kept |
| 1.3b Isolated MCP canary (clone DB; not prod) | **Verified** — tools/list (31), stage/commit invoke, error path; prod MCP untouched |
| 1.3c Governed ontology apply | **Landed** — `ontology_applies` → `APPLY_ONTOLOGY_PROPOSAL`; legacy apply tool kept |
| 1.4 B7 protection (fail-closed) | **Accepted** — name-link OFF; immutable version hash; LearningItems untouched |
| 1.4b B7 source-managed supersede | **Provisional close** — ordinary-path ownership gate + permission registry verified ([b7](milestone-m-b7-contract.md), [2026-12-19](milestone-m-owner-decisions-2026-12-19.md)) |
| 1.5 Provenance plan ops | **Landed** — `ENSURE_SOURCE` / `INGEST_SOURCE_CONTENT` / `ADD_EVIDENCE`; catalog_import integrated |
| 1.6 Identity merge/alias | **Landed** — `MERGE_ENTITY` / `ADD_ENTITY_ALIAS` (legacy MCP tools kept) |
| 1.7 Conflicts | **Classified** — dismiss/status-only resolve operational ([2026-12-19b](milestone-m-owner-decisions-2026-12-19b.md)) |
| 1.8 MQ repair + nested identity | **Landed** — `supersession_repairs`; nested EntityInput; clarification → new plan |
| 1.9 Merge safety | **Landed** — reject Learning/TimeEvent/source/assessment/external-ref remaps |
| 1.10 Remaining Phase 1 regression + inventory | **Landed** — full suite 560 passed; write-capability comparison recorded; legacy tools kept |
| 1.11 Authorization, preview, frozen merge | **Landed** — per-op authz; READY preview; ADR-007 rewrite frozen; 569 passed ([gates](milestone-m-engine-final-gates.md)) |

### Phase 1 — Engine completeness

Extend prepare/commit so every governed write has:

1. Semantic resolution before READY  
2. Assumptions + negative dependencies  
3. Atomic apply  
4. Concurrency / stale handling  

Add plan op / intent coverage for corrections, merge/alias, ontology apply, provenance, feedback, conflicts, MQ repair **as required by inventory**. Classify purely operational rows as non-governed if owner-agreed.

### Phase 2 — B7 minimum source-update contract

- Authorized source may update **its** managed facts via prepare/commit  
- Independently asserted statements untouched  
- Personal LearningItems + assessment history untouched  
- Conflicts → explicit outcomes (no silent resolve)  
- If too large: **disable** incomplete update entrypoints rather than ship unsafe path  

### Phase 3 — Consumer migration + remove legacy surfaces

- Update in-repo callers, skills, plugin docs  
- Coordinate Trim/assistant cutover  
- Delete or hard-fail legacy write routes/tools  
- Remove MutationRunner from service entrypoints; delete or reduce to internal audit helper only if still needed  

### Phase 4 — Release candidate

- Commit remediation  
- Immutable Git tag + app image digest  
- Re-run full regression + B/W/N on that exact candidate  

### Phase 5 — M3b deployment rehearsal

- PG role-equivalent clone (see [milestone-m-pg-compat-note.md](milestone-m-pg-compat-note.md))  
- Start candidate API/MCP/worker against migrated clone  
- Real HTTP/MCP smoke  
- Previous image + DB restore start  
- Runbook: stage image → migrate → start app; post-unfreeze rollback = explicit data-loss decision  

### Phase 6 — Owner GO gate

Final report only. No production action without explicit GO.

## Non-goals

New functional domains; history-preserving merges; Claim promotion; full sync platform; scheduled sync; auto deletion reconciliation; multi-authority conflict engines.
