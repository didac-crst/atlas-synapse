# Option B inventory — legacy writes vs prepare/commit

**Date:** 2026-12-19  
**Regression:** `569 passed` (full `tests/` suite)  
**Engine gates:** [milestone-m-engine-final-gates.md](milestone-m-engine-final-gates.md)  
**M4:** NOT AUTHORIZED  
**Production MCP refresh:** NOT AUTHORIZED  
**Legacy tool removal:** BLOCKED until functional parity + consumer migration + owner GO

Companion to [milestone-m-option-b-remediation-plan.md](milestone-m-option-b-remediation-plan.md) and [milestone-m-engine-coverage.md](milestone-m-engine-coverage.md). Owner classification: [milestone-m-owner-decisions-2026-12-19b.md](milestone-m-owner-decisions-2026-12-19b.md).

## Principle

Option B requires universal prepare/commit only for **authoritative governed knowledge changes**. Specialized operational workflows stay operational. Not every database write is a knowledge mutation.

## Completed operation comparison

| Legacy write capability | Surface | Classification | Prepare/commit coverage | Consumer path today |
| --- | --- | --- | --- | --- |
| `create_entity` | HTTP; MCP advanced | Governed | EQUIV (`CREATE_ENTITY`) | MutationRunner kept |
| `assert_statement` | HTTP; MCP agent | Governed | EQUIV (`ASSERT_STATEMENT`; nested `EntityInput` resolved before READY) | MutationRunner kept |
| `assert_batch` | HTTP; MCP agent | Governed | EQUIV core (bridge; nested `EntityInput`; AMBIGUOUS maps to CLARIFY; dry-run prepares READY) | prepare/commit default |
| `supersede_statement` / `correct_statement` | HTTP; MCP agent (`correct_statement`) | Governed | EQUIV (`SUPERSEDE_STATEMENT`) | MutationRunner kept |
| `retract_statement` | HTTP; MCP agent | Governed | EQUIV (`RETRACT_STATEMENT`) | MutationRunner kept |
| `merge_entity` | HTTP; MCP advanced | Governed | EQUIV (`MERGE_ENTITY`); unsafe Learning/TimeEvent/source/assessment/external-ref/curriculum remaps rejected; ULKM statement rewrite remains ADR-007 | MutationRunner kept |
| `add_entity_alias` | HTTP; MCP advanced | Governed | EQUIV (`ADD_ENTITY_ALIAS`); alias collisions block | MutationRunner kept |
| `ensure_source` | HTTP; MCP agent | Governed | EQUIV (`ENSURE_SOURCE`) | MutationRunner kept |
| `ingest_source_content` | HTTP; MCP agent | Governed | EQUIV (`INGEST_SOURCE_CONTENT`) | MutationRunner kept |
| `add_evidence` | HTTP; MCP advanced | Governed | EQUIV (`ADD_EVIDENCE`; evidence does not grant source authority) | MutationRunner kept |
| `apply_ontology_proposal` | HTTP; MCP agent | Governed | EQUIV (`APPLY_ONTOLOGY_PROPOSAL`) | MutationRunner kept |
| `propose_class` / `propose_predicate` / constraint / alias / class-parent | HTTP; MCP | Draft workflow | OUT (owner: draft-review) | MutationRunner kept |
| `challenge_ontology_review` / `answer_semantic_clarification` | HTTP; MCP agent | Draft workflow | OUT; resume via new prepare | MutationRunner kept |
| `answer_identity_clarification` | HTTP; MCP agent | Knowledge-changing resume | Plan path: BLOCKED → **new** prepare; READY immutable. Legacy answer still writes via MutationRunner | MutationRunner kept |
| `repair_supersession_integrity` | HTTP; MCP agent | Governed | EQUIV (`REPAIR_SUPERSESSION_INTEGRITY`; freeze at prepare; commit applies only) | MutationRunner kept |
| MQ diagnostic inspection | HTTP admin; post-write inspect | Read-only / operational | OUT | Unchanged |
| `resolve_conflict` / `dismiss_conflict` | HTTP; MCP advanced | Operational (status-only) | OUT; current APIs never mutate statements. Knowledge-changing resolution must use prepare/commit | MutationRunner kept |
| `report_feedback` / `resolve_feedback` | HTTP; MCP | Operational | OUT; knowledge fixes → prepare/commit | MutationRunner kept |
| Learning scope/node/publish/clone/enroll/migrate/item/assessment/correct | HTTP; MCP advanced | Governed (functional domain) | EQUIV (`LEARNING_APPLY`) | Already prepare/commit |
| Catalog import | Internal | Governed | EQUIV (`ENSURE_SOURCE` / `INGEST` / `ADD_EVIDENCE` + `LEARNING_APPLY`) | prepare/commit |
| `upsert_time_event` / `delete_time_event` | HTTP; MCP agent | Governed (functional domain) | EQUIV | Already prepare/commit |
| `stage_changes` / `commit_changes` | HTTP operations; MCP agent | Universal engine | EQUIV surface in workspace | prepare/commit |
| `acknowledge_notifications` | HTTP; MCP agent | Operational | OUT | Allowed |
| `actors/ensure` | HTTP admin | Bootstrap | OUT | Allowed |
| B7 source-managed updates | Plan supersede/retract | Governed | Provisional EQUIV; do not expand unless regression finds a defect | Plan path gated |

## Remaining engine / migration gaps

- Most legacy HTTP/MCP write tools still call MutationRunner: **LEGACY-KEPT**
- Isolated Phase 3 canaries passed; see [milestone-m-phase3-report.md](milestone-m-phase3-report.md)
- ChatGPT assistant-level migration is **not** complete; live connector remains stale
- Production MCP image still stale (~22 tools): no refresh authorized
- Operational MutationRunner remainder: audit/idempotency only (conflicts, feedback, draft ontology review)
- Production HTTP/MCP legacy governed writes remain enabled until authorized cutover

## Consumers

| Consumer | Impact |
| --- | --- |
| ChatGPT tunnel (agent surface) | Primary live writer |
| Trim | No write tools found; confirm with owner |
| In-repo skills/plugin/tests/scripts | Large migration surface |
| atlas-explorer | Reads only |
| Learning seeding + catalog import | prepare/commit |

## Production

NO-GO
