# Milestone M1 — System regression and compatibility

**Date:** 2026-12-18  
**Git:** `649e8c903f6a2f21992115c81ed948722ccf811e` (working tree includes M1 fixes)  
**Migration head:** `l1a2b3c4d5e6`  
**Test DB:** clean `semantic_memory_test` via `scripts/m1_reset_test_db.sh`  
**Gate result:** **PASS WITH FINDINGS**  
**Production:** **NOT AUTHORIZED**

Architecture and feature set remain frozen. No production deploy.

---

## 1. Verdict

| Criterion | Result |
| --- | --- |
| Clean isolated test DB | **PASS** |
| Full regression suite | **PASS** — **521 passed** (0 failed) after M1 fixes |
| MCP contract tests | **PASS** (`test_mcp_server`, `test_mcp_agent_surface`) |
| Mixed ULKM + TimeEvents + Learning | **PASS** (`test_m1_mixed_changeset`) |
| Injected / abandoned plan leaves no partial entities | **PASS** |
| Universal prepare/commit coverage of **all** writes | **FINDING** — dual engines remain |

**M1 does not authorize M4.** Proceed to M2 with the legacy-mutation finding open.

---

## 2. Clean test database

| Action | Detail |
| --- | --- |
| Script | `scripts/m1_reset_test_db.sh` |
| Method | `DROP`/`CREATE` `semantic_memory_test` + `alembic upgrade head` |
| Post-reset | 0 entities, 0 proposals, alembic `l1a2b3c4d5e6` |
| Pollution control | Concurrent Learning tests that `session.commit()` still pollute across runs; **reset before suite** is mandatory for M |

---

## 3. Full regression

```text
521 passed, 1 warning in ~192 s
```

Reset → full `pytest tests/` on allowlisted `semantic_memory_test` only.

### Defects found and fixed during M1

| Defect | Root cause | Fix |
| --- | --- | --- |
| `test_assert_batch_default_compact` | Compact prepare/commit bridge left `summary.entities_created=0` while `entity_ids` showed CREATED | `summarize()` prefers `entity_ids`/`statement_ids` when present |
| Cross-source Kubernetes reuse | Exact name match is SUPPORTING-only → AMBIGUOUS without decisive external_ref | Catalog importer links catalog `external_ref` onto unique name+class match before prepare |
| Sibling supersede scan (L hangover) | `limit=100` list miss | JSONB key query (already landed in L closure) |

---

## 4. Mutation path inventory (legacy coverage)

Full table: [milestone-m1-mutation-inventory.md](milestone-m1-mutation-inventory.md) (complete surface → mechanism map).

### 4.1 Two engines (+ REPO_DIRECT)

| Engine | Role |
| --- | --- |
| **Prepare/commit** (`MutationPlanService`) | Assumption-set plans, sync/async worker, Learning `LEARNING_APPLY`, TimeEvents, `prepare_constructed`, `assert_batch` when bridged |
| **MutationRunner** | Legacy idempotent write wrapper: direct service body under constraint names — **not** an AssumptionSet execution plan |
| **REPO_DIRECT** | Notification ack, actor ensure, clarification issue rows, knowledge-ingestion staging — outside both engines |

This is the primary architectural risk called out for M: **two mutation philosophies remain.**

### 4.2 Paths using prepare/commit

| Surface | Entrypoint | Notes |
| --- | --- | --- |
| HTTP/MCP stage + commit | `MutationPlanService.prepare_constructed` / `commit` | Canonical |
| HTTP/MCP `assert_batch` | Bridge when `ASSERT_BATCH_VIA_PREPARE_COMMIT=true` (**default True**) | Unsupported shapes / `dry_run` → MutationRunner |
| MCP/HTTP TimeEvents upsert/delete | `TimeEventService` → `prepare_constructed` | Covered |
| MCP/HTTP Learning mutations | `LearningService._submit` → `submit_prepared` + `LEARNING_APPLY` | Covered |
| Learning catalog import entities + tree | `prepare_constructed` / `commit_scope_tree` | Covered; provenance still runner |
| Async mutation worker | Leases READY plans → commit | Covered |

### 4.3 Paths still on MutationRunner (bypass prepare/commit AssumptionSet)

| Surface | Service | Risk |
| --- | --- | --- |
| MCP/HTTP `create_entity` | `EntityService` | Parallel write path |
| MCP/HTTP `merge_entity`, `add_entity_alias` | `EntityService` | Parallel |
| MCP/HTTP `assert_statement`, supersede/correct/retract | `StatementService` | Parallel — primary assistant write path historically |
| Clarification resume → assert | `WriteClarificationService` → statement | Still off prepare/commit |
| MCP/HTTP ontology propose/apply | `ProposalService` | Live ontology apply not via plan ops |
| MCP/HTTP source ensure/ingest/evidence | `ProvenanceService` | Parallel (incl. catalog import provenance) |
| Conflicts / feedback / MQ repair | respective services | Parallel |
| `assert_batch` fallback | `BatchService._assert_batch_body` | When bridge rejects shape or flag false |

### 4.4 Also not prepare/commit

| Surface | Mechanism | Notes |
| --- | --- | --- |
| Notification acknowledge | REPO_DIRECT | Inbox ack outside plan/runner |
| Actor ensure | REPO_DIRECT | Admin bootstrap |
| Knowledge ingestion working-state | REPO_DIRECT / OTHER | **Phase F domain commit not implemented** |

### 4.5 Coverage conclusion

| Question | Answer |
| --- | --- |
| Do **new** Learning/TimeEvents/ops paths use prepare/commit? | **Yes** |
| Does default `assert_batch` use prepare/commit? | **Yes** (flag default true; conditional fallback) |
| Do **legacy** entity/statement MCP tools use prepare/commit? | **No** — MutationRunner |
| Ontology apply / provenance / feedback? | **No** — MutationRunner |
| Knowledge ingestion live commit? | **Absent** (Phase F) |
| Single mutation philosophy achieved? | **Not yet** |

**Recommendation for later gates (not implemented in M1):** either (a) bridge `create_entity` / `assert_statement` through prepare/commit like `assert_batch`, or (b) explicitly accept MutationRunner as a constrained legacy façade with a deprecation schedule — owner decision, no silent waive.

---

## 5. MCP compatibility

| Suite | Result |
| --- | --- |
| `tests/test_mcp_server.py` | PASS (in full suite) |
| `tests/test_mcp_agent_surface.py` | PASS |
| Compact `assert_batch` summary (assistants) | Fixed in M1 |

Production assistants that still call `create_entity` / `assert_statement` remain on MutationRunner (see §4). Contract shapes unchanged; engine underneath differs from Learning/TimeEvents.

---

## 6. Mixed changesets and rollback

| Check | Result |
| --- | --- |
| Single prepare: Person + Concept + description + TimeEvent | PASS |
| Learning scope targeting that Concept | PASS (separate `LEARNING_APPLY` — documented boundary) |
| READY plan abandoned → no entity rows | PASS |

Whole-import Learning atomicity remains as documented at L closure (entity batches ≠ Learning tree transaction).

---

## 7. Open items carried to M2/M3

1. **Legacy MutationRunner coverage decision** (critical)  
2. B/W/N matrix (M2)  
3. Authz matrix across domains (M2)  
4. Worker/notification reliability (M2)  
5. Production clone content-hash reconciliation + app+DB rollback drill (M3)  
6. Test hygiene: prefer nested transactions over `session.commit()` in concurrent tests  

---

## 8. Gate decision

**M1: PASS WITH FINDINGS** — system regression is green on a clean DB; MCP compact batch compatibility restored; cross-source catalog reuse hardened.

**Blocker for claiming “one universal mutation lifecycle”:** legacy entity/statement (and related) writes still use MutationRunner.

**Next:** M2 operational reliability and security.  
**M4 production cutover remains NOT AUTHORIZED.**
