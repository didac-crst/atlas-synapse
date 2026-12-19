# Milestone L — durable ingestion remediation

**Date:** 2026-12-18  
**Fresh clone:** `atlas_synapse_learning_remediation` (kept)  
**Comparison clone:** `atlas_synapse_learning_clone` (kept, prior remediation)  
**Head:** `l1a2b3c4d5e6`  
**Closure:** superseded by [milestone-l-closure.md](milestone-l-closure.md) (**CLOSED**; production still NO-GO)

Machine JSON: [milestone-l-remediation-report.json](milestone-l-remediation-report.json).  
Scripts: `scripts/learning_remediation_on_fresh_clone.sh`, `scripts/learning_l_remediation_validation.py`.

---

## Verdict

The Learning six-table architecture remains accepted. The failure mode was
**ingestion philosophy**, not schema. Remediation replaces the Document/FK-registry
importer with a durable path that:

1. Resolves **canonical ULKM entities** via prepare/commit + `external_reference`
2. Builds the **Learning scope tree** in one atomic `LEARNING_APPLY` (draft → publish)
3. Preserves **source record identity** on `Source` / `SourceContentRevision`
4. Does **not** treat one CSV prompt as one ULKM entity
5. Does **not** mechanically assert `coversKnowledge` for tree membership

**Production was not touched.** No production ontology mutation or deploy.

---

## 1. Durable importer

| Component | Location |
| --- | --- |
| Classification / knowledge keys | `services/learning/catalog_classify.py` |
| Prepare/commit catalog import | `services/learning/catalog_import.py` |
| Batched scope apply | `LearningService.commit_scope_tree` |
| Ontology bootstrap (clone/test) | `seeding/learning_ontology.py` (+ `Technology`) |

**Identity separation**

| Identity | Example |
| --- | --- |
| Source record | `gcp-pca:row:…:142` inside revision JSON |
| Canonical ULKM entity | `Kubernetes` · `external_ref gcp-pca-catalog / knowledge:…` |
| Scope node | `learning_scope_node` under curriculum version `pca-v1` |

---

## 2. Semantic classification audit (fresh clone)

PCA CSV: **319** source rows → **73** unique knowledge entities (not 319).

| Class | Count |
| --- | ---: |
| Concept | 62 |
| Technology | 8 |
| Skill | 2 |
| LearningObjective | 1 |
| Document placeholders as targets | **0** |

| Material kind | Records |
| --- | ---: |
| Clean knowledge labels | 48 |
| Assessment questions (source material) | 271 |

**Representative samples**

| Source content | Interpretation |
| --- | --- |
| Elasticity | Concept (`label:elasticity`) |
| Kubernetes / GKE vignettes | Technology (`tech:kubernetes`) — shared |
| Google Cloud Run | Technology |
| OCR exam vignette | Assessment question → mapped to slide/tech topic, **not** its own entity |
| Curriculum / Certification | Curriculum + Certification + justified `preparesFor` |

**`coversKnowledge` from curriculum for tree membership:** **0** (by design).

---

## 3. Performance (fresh clone)

| Phase | Duration |
| --- | ---: |
| Prepare (parse/classify/consolidate) | 0.03 s |
| Resolution / idempotency check | <0.01 s |
| Entity prepare/commit (batched) | 6.7 s |
| Learning tree apply + publish | 0.29 s |
| **Total first import** | **~7.1 s** (was ~211 s sequential) |

---

## 4. True idempotency (not uniqueness alone)

| Test | Result |
| --- | --- |
| Re-import identical catalog | **reused** same scope in **65 ms**; no duplicate entities/nodes |
| Same version, mutated content | **explicit conflict** (content hash mismatch) |
| New version `pca-v2` | New scope; same curriculum; knowledge external_refs reused |
| Twin curriculum sharing knowledge | Distinct curriculum entity; overlapping target entity ids |
| Publish without targets (injected) | Rejected before apply; no published partial curriculum |
| Case-study fixture | Group under root; multi-entity scenario; no new table |

---

## 5. Merge policy

| Topic | Decision |
| --- | --- |
| Unsafe Learning entity merge | Reject (required) |
| History-preserving LearningItem merge | **Deferred from v1** — documented; never silent discard/reassign |

---

## 6. Integration / regression

| Check | Result |
| --- | --- |
| Focused Learning + catalog + mutation + db_safety | **55 passed** |
| `test_proposals::test_apply_revalidates_against_current_ontology` | **Fails consistently** (3/3) on shared test DB — isolation/investigation item for M; not a flake in the strict sense |
| B/W/N gaps | **Remain visible** as Milestone M obligations — not waived |
| Pre-existing ULKM | Fresh dump restore: 1334 entities / 6017 statements; after import 1412 / 6035 (+78 entities, +18 statements — catalog + descriptions/`preparesFor`) |

---

## 7. Closure

Final checks completed in [milestone-l-closure.md](milestone-l-closure.md):
provenance reconciliation, cross-source identity, import recovery, ontology
regression root cause. B/W/N and cutover → [milestone-m-validation-plan.md](milestone-m-validation-plan.md).

**Milestone L CLOSED. NO-GO production until M.**
