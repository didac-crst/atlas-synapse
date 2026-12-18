# Milestone L — final semantic validation

**Date:** 2026-12-18  
**Clone:** `atlas_synapse_learning_clone` (kept)  
**Head:** `l1a2b3c4d5e6`  
**Closure:** **OPEN** — **NO-GO production**

Machine JSON: [milestone-l-final-report.json](milestone-l-final-report.json).  
Script: `scripts/learning_final_l_validation.py`.

---

## 1. Ontology class assignment of +323 entities (your point A)

**Initial import (bug):** all Learning targets were created as **`Document`**.

| Class | Count after clone remediation |
| --- | ---: |
| Concept | 236 |
| LearningObjective | 80 |
| Skill | 4 |
| Curriculum | 2 |
| **Total remediated** | **322** (+1 Person learner elsewhere) |

**Governed ontology applied on clone only:**

| Added class | Parent | Status |
| --- | --- | --- |
| Concept | Thing | APPLIED |
| Curriculum | Thing | APPLIED |
| LearningObjective | Thing | APPLIED |
| Certification | Thing | APPLIED |

| Added predicate | Status |
| --- | --- |
| coversKnowledge | APPLIED |
| requiresKnowledgeOf | APPLIED |
| addressesKnowledge | APPLIED |
| preparesFor | APPLIED |

**Learning does not depend on `PCAConcept`.** That class still has **0 instances**. Tables FK to `entity.id` only.

---

## 2. Semantic quality (your point B)

### Initial finding (confirmed)

The +323 entities were **named placeholders**: class `Document`, **0** descriptions, **0** aliases, **0** external refs, **0** ULKM statements. That is exactly the “identity registry” failure mode.

### Why statement count stayed 6017 during import

Learning hierarchy was written only to `learning_scope` / `learning_scope_node`. No ULKM `contains*` / `relatedTo` edges were asserted. **Counts alone looked clean; content for new entities was empty.**

### Content integrity of pre-existing ULKM

- Pre-import statements still present: **6017**
- Spot-checked recent production-era statements (Florian/Didac/Airbus `relatedTo`, `description`, `actor`, `hasParticipant`, `source`) — content intact
- After sample enrichment: statements **6041** (+24 = 12×`description` + 12×`coversKnowledge`)

### Representative remediation

Elasticity, Agility, Availability, Latency, CapEx, etc. reclassified to **Concept** and given description + `Curriculum coversKnowledge Concept` edges (sample of 12). Full 319-set provenance still incomplete.

---

## 3. PCA completeness reconciliation (your point D)

| Dataset | What it is | Scale |
| --- | --- | --- |
| **B1 synthetic bench** | Stress test in `pca_bench_on_clone.sh` | 6 sections, 88 concepts, 199 `relatedTo` |
| **L CSV import** | Real `gcp-pca` exam-style concept bank | 34 chapters, 319 unique `source_prompt`s |

**These are not the same catalog.** Claiming “completeness” vs the 88-concept bench is incorrect. Completeness vs the CSV source used for Learning import: **319/319 targets**, 35 group nodes (root+chapters), **0 case-study branches**, **0 reused prior ULKM entities**.

---

## 4. Performance (your point C)

| Measurement | Result |
| --- | --- |
| Original full import | **211 s** (~1.5 targets/s wall) |
| Dominant cost (estimate) | **354 sequential node LEARNING_APPLY round-trips** |
| Probe: 20 Concept batch AUTO | **1.1 s** (~0.055 s/entity) |
| Idempotent re-create `pca-v1` | **blocked in 9 ms** |
| Premature optimize? | **No** — batch node upserts into one plan first if needed |

Prep vs commit are not separately instrumented in AUTO results today; wall clock wraps `prepare_constructed(AUTO)`.

---

## 5. Integration validation

| Area | Result |
| --- | --- |
| C1–C28 | 27 PASS / C3 N/A (prior report) |
| Focused regression (Learning/K/J/MCP/db_safety) | Green; 1 `test_proposals` flake observed on shared test DB |
| MCP list scopes + tree | OK (3 scopes, 354 nodes) |
| Staged prepare → explicit commit | READY → COMMITTED |
| MERGE_REJECT (unsafe Learning merge) | **PASS** |
| MERGE_PRESERVE (history-preserving merge) | **NOT_IMPLEMENTED** |

### B/W/N (individual)

See JSON `bw_n_matrix`. Highlights: B1 PASS; B2 PASS_WITH_LIMITATIONS; B5/B9 PARTIAL; B7/B8 NOT_IMPLEMENTED; several J-era scenarios NOT_RETEST_THIS_PASS; W3 PASS; MERGE_PRESERVE NOT_IMPLEMENTED.

---

## 6. Remaining before L close

1. Durable import path: correct class at create time + external_ref + descriptions for all targets  
2. Full catalog provenance (not sample-only)  
3. Case-study modelling decision  
4. Explicit waive or re-run of B/W/N gaps for Milestone M  
5. Optional history-preserving Learning merge strategy  

**Recommendation: keep Milestone L OPEN. NO-GO production.**
