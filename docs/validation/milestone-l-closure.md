# Milestone L — closure

**Date:** 2026-12-18  
**Status:** **CLOSED**  
**Production:** **NO-GO** (cutover owned by Milestone M)  
**Architecture:** six-table Learning **frozen**; no new tables/domains

Clones kept for comparison: `atlas_synapse_learning_clone`, `atlas_synapse_learning_remediation`.

---

## Decisions locked at closure

| Topic | Decision |
| --- | --- |
| Assessment-question provenance | **SourceContentRevision** record map (v1). No Claim promotion required |
| History-preserving LearningItem merge | **Deferred** from v1; unsafe merges rejected |
| B/W/N system benchmarks | **Transferred to Milestone M** (block cutover, not L closure) |
| Functional architecture | Frozen — ULKM + prepare/commit + Learning tables |

---

## Final closure checks

### 1. Provenance (accepted for v1)

| Check | Result |
| --- | --- |
| Retrieve revision + record locators | PASS (`retrieve_catalog_records`) |
| Map questions → knowledge targets | PASS |
| Reconcile all **319** source records | PASS — **319 mapped / 0 unmapped / 0 ambiguous** |
| Of which assessment questions | **271** mapped as source material |
| Clean knowledge labels | **48** |
| Claim promotion | Explicitly **not required** for v1 |

### 2. Cross-source canonical identity

| Check | Result |
| --- | --- |
| Independent `cka-curriculum` external_ref for Kubernetes | PASS |
| PCA catalog import reuses same Technology entity by name+class | PASS |
| No duplicate `Kubernetes` Technology | PASS (count remains 1) |
| Reuse does not depend solely on `gcp-pca-catalog` external_ref | PASS |

### 3. Import recovery and atomicity

| Check | Result |
| --- | --- |
| Stop after ULKM entities, before Learning tree | PASS — `entities_committed`, **no published scope** |
| Resume full import | PASS — reuses entities, publishes once |
| Concurrent identical imports | PASS — **one** curriculum version scope; no duplicate Kubernetes |
| Idempotent plan replay (timeout-style) | PASS — same `idempotency_key` returns prior plan |

**Atomicity boundaries (documented, not over-claimed):**

| Boundary | Atomic? |
| --- | --- |
| ULKM entity batches | Separate prepare/commit changesets (idempotent via `external_ref`) |
| Source revision write | Separate from Learning tree |
| Learning tree + publish | **Single** `LEARNING_APPLY` |
| Whole import (entities + tree) | **Not** one DB transaction — durable + recoverable + idempotent |

### 4. Ontology regression (`test_apply_revalidates_against_current_ontology`)

| Finding | Detail |
| --- | --- |
| Not a flake | Failed **3/3** with stable behaviour |
| Not mere test isolation | Root cause was **stale test expectations** vs current engine |
| Actual behaviour | Second propose for an open key **reuses** the open proposal (`open_proposal_reused`); after accept, re-apply is **not applyable** |
| Revalidation still works | `_revalidate_before_apply` raises `ONTOLOGY_REUSE_RECOMMENDED`; post-accept propose returns `REUSE_RECOMMENDED` |
| Hardening | `supersede_open_sibling_proposals` no longer scans a bounded `limit=100` list — queries siblings by JSONB key |

Test updated to assert the real contracts. **Not waived.**

---

## Regression snapshot

`tests/test_proposals.py::test_apply_revalidates_against_current_ontology`  
`tests/test_learning_l_closure.py`  
`tests/test_learning_catalog_import.py`  

→ **13 passed**

---

## Hand-off to Milestone M

See [milestone-m-validation-plan.md](milestone-m-validation-plan.md).

**L closed. Production remains NO-GO until M acceptance.**
