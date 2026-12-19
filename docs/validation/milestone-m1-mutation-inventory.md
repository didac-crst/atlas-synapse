# Milestone M1 — durable mutation path inventory

**Date:** 2026-12-18  
**Gate:** M1 companion artifact  
**Production:** NOT AUTHORIZED  

Complete inventory of durable write paths and mutation mechanisms.  
Mechanisms: `PREPARE_COMMIT` | `BATCH_BRIDGE_TO_PREPARE` | `MUTATION_RUNNER_DIRECT` | `REPO_DIRECT` | `OTHER`.

---

## Summary

| Mechanism | Verdict |
| --- | --- |
| Learning HTTP/MCP + TimeEvents + stage/commit + worker | **PREPARE_COMMIT** |
| `assert_batch` (default) | **BATCH_BRIDGE_TO_PREPARE** (fallback runner) |
| Legacy entity/statement/ontology/provenance/conflicts/feedback/MQ | **MUTATION_RUNNER_DIRECT** |
| Notification ack, actor ensure, clarification issue, knowledge staging | **REPO_DIRECT** / staging |
| Knowledge ingestion Phase F domain commit | **Not implemented** |

**Two mutation philosophies remain.** New domains use prepare/commit; many production assistant write tools still use MutationRunner.

---

## All durable write paths

| surface | service entrypoint | mechanism | risk if bypass |
| --- | --- | --- | --- |
| `POST /v1/execution-plans/prepare` / MCP `stage_changes` | `MutationPlanService.prepare_constructed` | PREPARE_COMMIT | None |
| `POST /v1/execution-plans/commit` / MCP `commit_changes` | `MutationPlanService.commit` | PREPARE_COMMIT | None |
| mutation worker | `MutationWorker.process_claimed` | PREPARE_COMMIT | None |
| `POST /v1/batches/assert` / MCP `assert_batch` | `BatchService.assert_batch` | BATCH_BRIDGE (default) else MUTATION_RUNNER | Legacy skips plan assumptions/idempotent `plan_id` |
| `POST /v1/entities` / MCP `create_entity` | `EntityService.create_entity` | MUTATION_RUNNER | Parallel write path |
| `POST /v1/entities/merge` / MCP `merge_entity` | `EntityService.merge_entity` | MUTATION_RUNNER | Identity merge outside plan |
| `POST /v1/entities/aliases` / MCP `add_entity_alias` | `EntityService.add_entity_alias` | MUTATION_RUNNER | Same |
| `POST /v1/statements` / MCP `assert_statement` | `StatementService.assert_statement` | MUTATION_RUNNER | Primary single-fact write bypass |
| supersede / correct / retract | `StatementService.*` | MUTATION_RUNNER | Same |
| answer-identity-clarification | resumes `assert_statement` | MUTATION_RUNNER | Clarification resume off plan |
| issue write-clarification | `WriteClarificationService.issue_for_assert` | REPO_DIRECT | Outside plan/op audit coupling |
| MQ repair-supersession | `SupersessionIntegrityRepairService.repair` | MUTATION_RUNNER | Quality repair outside plan |
| sources ensure / content / evidence | `ProvenanceService.*` | MUTATION_RUNNER | Provenance outside plan |
| conflicts resolve / dismiss | `ConflictService.*` | MUTATION_RUNNER | Metadata status not plan-governed |
| cardinality conflict insert | nested in assert | REPO_DIRECT (in runner) | Side-channel during assert |
| ontology propose / challenge / answer / apply | `ProposalService.*` | MUTATION_RUNNER | Live ontology apply not via plan ops |
| feedback report / resolve | `FeedbackService.*` | MUTATION_RUNNER | Outside plan |
| TimeEvents upsert / delete | `TimeEventService.*` | PREPARE_COMMIT | None |
| Learning scopes / nodes / publish / clone / enroll / migrate / items / assessments / correct | `LearningService.*` → `_submit` | PREPARE_COMMIT | None |
| internal `commit_scope_tree` | `LearningService.commit_scope_tree` | PREPARE_COMMIT | None |
| Learning catalog import | entities+tree PREPARE_COMMIT; provenance MUTATION_RUNNER | Mixed atomicity (`whole_import_atomic=False`) |
| notifications acknowledge | `NotificationService.acknowledge` | REPO_DIRECT | Ack outside runner/plan |
| actors ensure (admin) | `ActorService.ensure` | REPO_DIRECT | Bootstrap outside both engines |
| KnowledgeIngestion working-state | `KnowledgeIngestionService.*` | REPO_DIRECT / OTHER | Staging only; **no Phase F commit** |

---

## Critical answers (M1 questions)

### `assert_batch` → prepare?

**Yes, conditionally.** Default `ASSERT_BATCH_VIA_PREPARE_COMMIT=True`. Falls back to MutationRunner on `dry_run`, flag false, or unsupported shapes (nested EntityInput / `object_json` / bridge ValidationFailed).

### `create_entity` / `assert_statement` → prepare?

**No.** Always MutationRunner. Plan commit uses `CommitEngine._apply_*` only when a plan commits.

### Ontology proposal apply → prepare?

**No.** `ProposalService.apply_proposal` → MutationRunner → ontology repos.

### Knowledge ingestion commit?

**Not implemented** (Phase F). Working-state exists; no live ULKM domain commit path.

### Learning / TimeEvents?

**All HTTP/MCP Learning writes and TimeEvent upsert/delete use PREPARE_COMMIT.** Catalog import provenance still MutationRunner.

---

## Owner decision still required

Either:

1. Bridge legacy `create_entity` / `assert_statement` (and related) through prepare/commit like `assert_batch`, or  
2. Explicitly accept MutationRunner as a constrained legacy façade with a deprecation schedule.

No silent waiver. Architecture frozen for M — decision recorded for M4 readiness; no redesign in this gate.
