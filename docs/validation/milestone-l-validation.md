# Milestone L validation report

**Date:** 2026-12-18  
**Branch:** `feature/learning` / `next` @ Learning head `l1a2b3c4d5e6`  
**Verdict:** Learning validation advanced; **Milestone L remains OPEN**. **NO-GO production.**

Machine-readable clone report: [milestone-l-clone-report.json](milestone-l-clone-report.json).  
Script: `scripts/learning_validate_on_clone.sh` (keeps `atlas_synapse_learning_clone` by default).

---

## 1. Acceptance matrix C1–C28

| ID | Scenario | Status | Evidence |
| --- | --- | --- | --- |
| C1 | Concurrent assessments same item | **PASS** | `test_c1_concurrent_assessments_same_item` (true threads + retry) |
| C2 | Upsert item + assess concurrent | **PASS** | `test_c2_concurrent_upsert_item_and_assess` |
| C3 | *(gap in original matrix)* | **NOT APPLICABLE** | No C3 defined in next-learning.md |
| C4 | Enroll draft scope | **PASS** | `test_enroll_draft_rejected` |
| C5 | Mutate published scope | **PASS** | `test_scope_publish_and_immutability` |
| C6 | Parent cross-scope | **PASS** | `test_c6_parent_cross_scope` |
| C7 | Cycle in parent chain | **PASS** | `test_cycle_blocked_and_clone` |
| C8 | Target without entity | **PASS** | `test_c8_target_without_entity` |
| C9 | Cross-learner result | **PASS** | `test_c9_cross_learner_result_blocked_by_authz` |
| C10 | Merge entities with Learning FKs | **PASS** | `test_c10_merge_blocked_with_learning_items` |
| C11 | Delete entity with Learning FKs | **PASS** | `test_c11_delete_entity_with_learning_fk_restrict` |
| C12 | Abandon enrollment | **PASS** | `test_c12_abandon_enrollment_retains_history` |
| C13–C14 | Learn/assess without enrollment | **PASS** | `test_c13_c14_assess_without_enrollment` |
| C15 | Idempotent scope version | **PASS** | `test_c15_idempotent_scope_version` |
| C16 | Duplicate targets aggregation | **PASS** | `test_c16_duplicate_target_aggregation` |
| C17 | Unauthorized history read | **PASS** | `test_unauthorized_cross_learner` |
| C18 | Supersede result | **PASS** | `test_c18_supersede_append_only` + C21/C22 |
| C19 | Chrono vs reverse arrival | **PASS** | unit + `test_assessment_order_independence_and_late_arrival` |
| C20 | Late historical assessment | **PASS** | same as C19 |
| C21 | Correct old after later | **PASS** | `test_correction_as_known_vs_retrospective` |
| C22 | As-known-at vs retrospective | **PASS** | same + clone dogfood |
| C23 | Concurrent corrections | **PASS** | `test_c23_concurrent_corrections` |
| C24 | Concurrent parent edits → cycle | **PASS** | `test_c24_concurrent_parent_edits_serialized` |
| C25 | Modify published requirements | **PASS** | covered with C5 |
| C26 | Enrollment migration | **PASS** | `test_enrollment_migration_preserves_prior` + clone |
| C27 | Unknown vs zero | **PASS** | unit + assess score 0 |
| C28 | Unauthorized cross-learner | **PASS** | `test_unauthorized_cross_learner` |

---

## 2. Regression suite

Focused Learning / prepare-commit / TimeEvents / MCP agent / db_safety: **passing**.  
Full `pytest`: **503 passed**; remaining failures outside Learning path were observed as pollution/flake (`test_batch_response`, `test_proposals`) plus a now-fixed hardcoded alembic head assert. Re-run focused suites before treating full green as gate.

---

## 3. Production-clone validation

| Step | Result |
| --- | --- |
| Restore `manual-20261218T192431Z` → `atlas_synapse_learning_clone` | OK |
| Alembic → `l1a2b3c4d5e6` | OK |
| Pre counts | entities **1334**, statements **6017**, TimeEvents **0** |
| Post Learning tables | scopes **3**, nodes **714**, items **3**, assessments **3** |
| ULKM statements unchanged | **6017** (no competing hierarchy written) |
| Production `atlas_synapse` | **untouched** |

---

## 4. Ontology generalization

| Finding | Detail |
| --- | --- |
| `PCAConcept` class | Present, **0 instances** in dump |
| `CurriculumSection` | Present, **0 instances** |
| Predicates | `containsConcept`, `containsSection`, `coversConcept`, `mapsToPCAConcept` exist |
| Action on clone | **No class mutation** — nothing to reclassify |
| Unresolved | UUID-preserving Concept/Curriculum/LearningObjective seed still pending when PCAConcept instances appear |

---

## 5. PCA + Kubernetes import

| Metric | Value |
| --- | ---: |
| Source | `gcp-pca` CSV exam-style catalog |
| Chapters | 34 |
| Targets | 319 |
| Tree nodes | 354 (root + chapters + targets) |
| Completeness match | **true** |
| Duplicate version re-import | **blocked** |
| Import elapsed | ~211 s |
| Second curriculum | Kubernetes Fundamentals sharing 5 targets @ mastery **0.9** (PCA uses **0.7**) |

---

## 6. Dogfooding (clone)

Demonstrated: recursive tree retrieval, personal LearningItem outside curricula, shared items across PCA/K8s, multi-target assessment, late/corrective mastery (`as_known_at` **0.60** vs retrospective **0.85**), demonstrated zero, scope clone + enrollment migrate, learner-scoped authz, K8s enroll alongside migrated PCA.

---

## 7. MCP

Learning tools exercised via `LearningMCPTools` on clone (ADVANCED surface): list scopes, get tree (354 nodes). Progress/items envelope exercised in validation script.

Prepare/commit participation: all Learning mutations go through `LEARNING_APPLY` + AssumptionSet (same engine as ULKM/TimeEvents).

---

## 8. Remaining blockers for Milestone M

1. Explicit production cutover authorization  
2. Ontology generalization when PCAConcept instances exist (UUID-preserving)  
3. Production Learning schema migration  
4. Full PCA benchmark B1–B10 / W1–W3 / N1 on Learning path  
5. Optional: auto-reassign strategy for Learning FKs on entity merge (currently reject)

**GO continues for validation/hardening. NO-GO for production.**
