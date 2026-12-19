# Milestone M2 — Operational reliability and security

**Date:** 2026-12-18  
**Git:** `649e8c903f6a2f21992115c81ed948722ccf811e` (working tree includes M1/M2 validation artifacts)  
**Migration head:** `l1a2b3c4d5e6`  
**Test DB:** clean `semantic_memory_test` via `scripts/m1_reset_test_db.sh`  
**Gate result:** **PASS WITH FINDINGS**  
**Production:** **NOT AUTHORIZED**

Architecture and feature set remain frozen. No production deploy.  
History-preserving Learning merges and question-level Claim promotion remain **explicitly deferred**.

---

## 1. Verdict

| Criterion | Result |
| --- | --- |
| B1–B10 / W1–W3 / N1 matrix executed individually | **PASS WITH FINDINGS** — see §2 (B7 open) |
| Worker crash / lease expiry / concurrent commit | **PASS** |
| Notification atomicity + ack authz | **PASS** |
| Initiating actor / recipient / delegate | **PASS** |
| Learner-scoped authz | **PASS** |
| Stale plans / revoked permissions / conflicting writes | **PASS** |
| Silent waivers | **None** — B7 recorded as open finding |

**M2 does not authorize M4.** Proceed to M3 with findings open.

---

## 2. B / W / N matrix (re-executed)

| ID | Case | Status | Evidence |
| --- | --- | --- | --- |
| **B1** | Prepare + commit ~199 hierarchy statements | **PASS** | `test_pca_hierarchy_scale_prepare_commit` — 6+88 entities + 199 edges → `COMMITTED` |
| **B2** | Full catalog import into `learning_scope` + nodes | **PASS** | `test_catalog_import_batches_and_classifies` + mini CSV fixture (PCA-scale dump deferred to M3 clone) |
| **B3** | Disconnect during prepare; status recoverable by id | **PASS** | Async ACCEPTED plan retained; `get_plan` + `test_async_idempotent_resubmit` |
| **B4** | Timeout/disconnect during commit; idempotent retry | **PASS** | `test_commit_idempotent` + `test_idempotent_plan_replay_same_idempotency_key` + lease reclaim path |
| **B5** | Re-import same source → no duplicate external-ref entities | **PASS** | `test_catalog_import_true_idempotency` + `test_catalog_import_new_version_reuses_knowledge` |
| **B6** | Completeness vs source | **PASS** | Catalog import counts vs mini CSV; L closure reconciliation retained for PCA CSV |
| **B7** | Explicit source update preserves independently asserted / personal knowledge | **NOT_IMPLEMENTED** | No dedicated sync-v1 personal-knowledge preservation test/path exercised. **Requires owner waiver or deferral — not silently passed.** |
| **B8** | Interrupted import resume without duplication | **PASS** | `test_interrupted_import_recovery_no_partial_publish` — resume reuses entities, publishes once |
| **B9** | Prepare vs commit durations / sync vs async thresholds | **PASS (probe)** | Unit B1 completes in suite wall-clock ≪ 1 min; clone-scale timing deferred to M3 (`pca_bench_on_clone.sh` J-era ~14.6 s). No premature optimization. |
| **B10** | Parallel client fan-out backpressure | **PASS** | `test_backpressure_rejects_when_queue_full` — clear rejection at capacity |
| **W1** | Worker kill mid-prepare/commit → recoverable; no partial | **PASS** | `test_expired_lease_reclaimed_and_committed` simulates crashed COMMITTING worker (lease expired) → reclaim → `COMMITTED`. OS SIGKILL not separately instrumented; lease reclaim is the designed recovery. |
| **W2** | Abandoned job / lease expiry detectable | **PASS** | Same reclaim test; worker claims expired leases |
| **W3** | Concurrent `commit_changes` same plan → idempotent | **PASS** | `test_concurrent_commits_same_plan_one_mutation` |
| **N1** | Commit success ⇒ completion notification same txn | **PASS** | `test_sync_commit_notification_atomic` |

### Suite aggregates (this gate)

| Suite | Result |
| --- | --- |
| Ops + plan + bridge + Learning + TimeEvents focused | **67 passed** |
| Named B/W/N + authz evidence list | **23 passed** |

---

## 3. Worker / concurrency / notifications (re-run)

| Scenario | Test | Result |
| --- | --- | --- |
| Async ACCEPTED → worker AUTO commit | `test_async_accept_then_worker_auto_commits` | PASS |
| Lease expiry reclaim after mid-commit crash | `test_expired_lease_reclaimed_and_committed` | PASS |
| Concurrent commit same plan | `test_concurrent_commits_same_plan_one_mutation` | PASS |
| Concurrent Learning assessments / upserts | Learning acceptance C1/C2/C23/C24 (in 67-pass set) | PASS |
| Concurrent identical catalog import | `test_concurrent_identical_import_no_duplicate_published` | PASS |
| Notification atomic with commit | `test_sync_commit_notification_atomic` | PASS |
| Acknowledge | `test_acknowledge_notification` | PASS |
| Injected import failure rollback | `test_rollback_after_injected_failure` | PASS |

---

## 4. Authorization matrix

| Check | Evidence | Result |
| --- | --- | --- |
| Cross-actor inbox read blocked without delegate | `test_inbox_delegate_required_for_cross_actor_read` | PASS |
| Delegate keys enable cross-actor read | same | PASS |
| Recipient ack path | `test_acknowledge_notification` | PASS |
| Cross-learner Learning writes blocked | `test_unauthorized_cross_learner` | PASS |
| Cross-learner assessment result blocked | `test_c9_cross_learner_result_blocked_by_authz` | PASS |
| Permission revoked between prepare and commit | `test_permission_revoked_between_prepare_and_commit` | PASS |
| Stale plan (negative dependency / ontology revision) | `test_negative_dependency_makes_commit_stale` (+ related plan suite) | PASS |
| TimeEvent stale concurrency token | `test_stale_update_on_concurrency_token` | PASS |

---

## 5. Performance notes (no optimization)

- B1-scale prepare+AUTO commit is viable in unit DB; production-clone wall-clock belongs in M3.
- Backpressure is explicit (`queue is at capacity`) rather than silent overload.
- Catalog import remains **not** whole-import-atomic across entity batches + Learning tree (documented L boundary); curriculum publication atomicity holds.
- Bottleneck candidates (unchanged): identity adjudication cost, MCP tunnel timeouts on large sync batches, queue depth under fan-out — measure on clone in M3, do not tune here.

---

## 6. Open findings (no silent waiver)

1. **B7 NOT_IMPLEMENTED** — explicit source update preserving independently asserted / personal knowledge. Owner must waive, defer, or authorize implementation (implementation would be feature work; frozen unless owner lifts freeze for this gap).  
2. **Legacy MutationRunner dual engine** — carried from M1; still open.  
3. **W1** uses lease-expiry crash model, not live OS process kill of a worker container — acceptable for M2 if owner concurs; optional OS-kill drill can sit in M3 cutover rehearsal.  
4. Deferred by prior owner decision: history-preserving Learning merges; Claim promotion.

---

## 7. Gate decision

**M2: PASS WITH FINDINGS** — operational reliability, worker recovery, notification integrity, and domain authz are green on a clean test DB. B7 remains an explicit open acceptance gap.

**Next:** M3 production cutover rehearsal (clone only).  
**M4 production cutover remains NOT AUTHORIZED.**
