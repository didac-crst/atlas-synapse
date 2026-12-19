# Engine final gates — authorization, preview, frozen merge

**Date:** 2026-12-19  
**Regression:** `569 passed`  
**Consumer migration:** NOT STARTED  
**Production MCP refresh / M4:** NOT AUTHORIZED  

Phase 1 mutation coverage was accepted provisionally. These gates close the remaining engine requirements before Phase 3.

## Final matrix

| Requirement | Status | Evidence |
| --- | --- | --- |
| All governed operations covered | PASS | Plan ops: create/assert/supersede/retract/merge/alias/provenance/ontology apply/MQ repair/Learning/TimeEvents |
| All operation-specific authorizations enforced | PASS | `authorization.py` maps every `PlanOpType`; prepare checks; READY freezes `actor_capability` / source / learner assumptions; commit rechecks including revocation |
| `knowledge.write` does not imply `ontology.apply` | PASS | `test_knowledge_write_does_not_grant_ontology_apply` |
| Mixed-operation plans authorize every op | PASS | `test_mixed_plan_requires_every_operation_capability` |
| Commit actor cannot change | PASS | `test_commit_actor_cannot_change` |
| Revoked permission blocks commit | PASS | `test_ontology_apply_revoked_between_prepare_and_commit`; existing knowledge.write revoke test |
| Source-management is resource-level | PASS | ensure/ingest of an existing source requires manager permission; B7 statement updates unchanged |
| Cross-learner Learning writes denied | PASS | `test_cross_learner_learning_apply_rejected_at_submit` |
| Prepare is the preflight; preview inspects READY | PASS | `ExecutionPlanView.preview` lists actor, capabilities, anticipated ops, implicit writes |
| `assert_batch` dry-run uses prepare, no legacy fallback | PASS | Bridge prepares EXPLICIT READY; entities not persisted |
| MERGE_ENTITY freezes ADR-007 rewrite | PASS | `statement_rewrites` + `alias_transfers` frozen at prepare; extra refs → STALE; commit applies frozen payload only |
| Unsupported functional remaps still rejected | PASS | Learning/TimeEvent/assessment/source/curriculum checks remain |
| Identity clarification resume is a new prepare | PASS | Write clarification answer writes through prepare/commit; REJECT stays operational |
| No semantic decisions during commit | PASS | Commit revalidates frozen ops/assumptions and applies |
| No unsupported legacy fallback needed for engine surfaces | PASS | `assert_batch` no longer falls back to MutationRunner |

## Authorization model

1. **Prepare:** authenticated actor must hold the capability required by every op, plus resource permissions (source manager, B7 authority, learner access).
2. **READY:** plan remains bound to initiating `actor_id`; authorization dependencies are frozen in immutable assumptions.
3. **Commit:** actor must match; grants are rechecked. Revocation fails the plan with `UNAUTHORIZED_OPERATION` and applies nothing.

`admin` still satisfies capability checks, matching existing ActorService policy. It does not skip B7 source-manager checks.

## MutationRunner remainder

MutationRunner is still the **legacy consumer write gateway** and the **operational audit/idempotency wrapper**. It is not the semantic engine.

| Workflow | Classification | MutationRunner role today |
| --- | --- | --- |
| Conflict resolve/dismiss | Operational status-only | Audit/idempotency |
| Feedback report/resolve | Operational | Audit/idempotency |
| Ontology propose/challenge/semantic clarification | Draft workflow | Audit/idempotency |
| Identity clarification REJECT | Operational | Audit/idempotency |
| Identity clarification CHOSEN/CREATE_NEW | Governed write | Control-plane answer still audited here; knowledge write is prepare/commit |
| Legacy MCP/HTTP governed tools | LEGACY-KEPT until Phase 3 | Independent write path pending consumer migration |
| Notifications ack / actor ensure | Operational / bootstrap | Unchanged |

Operational workflows stay operational. They are not routed through semantic prepare/commit.

## Next

Consumer migration and isolated MCP discovery testing may proceed only after owner review of this gate. Production remains NO-GO.
