# Milestone L — Learning domain (design lock)

Status: **CLOSED** (2026-12-18). Architecture locked; durable catalog
ingestion accepted. Branch: `feature/learning` → `next`.
**Production remains NO-GO** — cutover owned by Milestone M.
See [validation/milestone-l-closure.md](validation/milestone-l-closure.md).

This document **supersedes** the earlier thin-`learning_item` / ULKM-Assessment
sketch and corrects the non–order-independent mastery sketch.

Contract overview: [next-architecture.md](next-architecture.md).  
ULKM vs functional tables: [ADR-014](adr/ADR-014-ulkm-vs-operational-tables.md).

---

## 1. Product questions

| Question | Owner |
| --- | --- |
| What exists in the world / corpus of knowledge? | ULKM |
| What programme am I pursuing? | `learning_enrollment` + `learning_scope` |
| What is the curriculum tree and its requirements? | `learning_scope_node` |
| What is my current competence regarding X? | `learning_item` |
| What evidence produced that estimate? | `learning_assessment` + `learning_assessment_result` |

**Mastery ≠ curriculum completion ≠ readiness.** Completion and readiness are
**calculated** from scope + items + policy; they are not independently writable
mastery columns.

---

## 2. Locked six-table model

| Table | Responsibility |
| --- | --- |
| `learning_scope` | Versioned programme boundary anchored to a ULKM curriculum (or similar) entity |
| `learning_scope_node` | Scope-specific hierarchy + requirements; optional ULKM target |
| `learning_enrollment` | Learner participation in a **specific** scope version |
| `learning_item` | Current personal learning state for `(learner, target)` — curriculum-independent |
| `learning_assessment` | Historical evaluation **session** |
| `learning_assessment_result` | Per-target historical result; append-only / supersession |

### Locked refinements (pre-implementation)

| Topic | Decision |
| --- | --- |
| Objective-level mastery | `LearningObjective` is a ULKM entity; use as `target_entity_id`. **No** `objective_entity_id` column |
| Predicate generalization | Prefer single `coversKnowledge` in v1 where semantics match; review other mappings individually |
| Organizational nodes | `target_entity_id` **NULL** allowed for structural groupings; **required** for assessable targets |
| Uniqueness | `UNIQUE (learner_entity_id, target_entity_id)` on `learning_item` |
| Hierarchy vs prerequisites | Distinct; tree ≠ must-learn-first |
| Curriculum-specific prerequisites | **Deferred for v1** (no JSON FK refs; no 7th table). ULKM `requiresKnowledgeOf` for semantic prereqs only |
| Mastery | Deterministic **full replay** of active evidence by assessment time — not incremental-from-stored |
| Enrollment uniqueness | One row per `(learner, scope_version)`; ≤1 **active** per `(learner, curriculum)` |
| Version migration | Close prior enrollment; create new — never overwrite `scope_id` |

---

## 3. ER diagram (PKs, FKs, cardinalities)

```mermaid
erDiagram
  ENTITY ||--o{ LEARNING_SCOPE : "curriculum_entity_id"
  ENTITY ||--o{ LEARNING_SCOPE_NODE : "target_entity_id (nullable)"
  ENTITY ||--o{ LEARNING_ENROLLMENT : "learner_entity_id"
  ENTITY ||--o{ LEARNING_ITEM : "learner_entity_id"
  ENTITY ||--o{ LEARNING_ITEM : "target_entity_id"
  ENTITY ||--o{ LEARNING_ASSESSMENT : "learner_entity_id"
  ACTOR ||--o{ LEARNING_ASSESSMENT : "evaluator_actor_id"
  SOURCE ||--o{ LEARNING_SCOPE : "source_id (opt)"
  SOURCE ||--o{ LEARNING_ASSESSMENT : "source_id (opt)"

  LEARNING_SCOPE ||--|{ LEARNING_SCOPE_NODE : "scope_id"
  LEARNING_SCOPE_NODE ||--o{ LEARNING_SCOPE_NODE : "parent_node_id"
  LEARNING_SCOPE ||--o{ LEARNING_ENROLLMENT : "scope_id"

  LEARNING_ASSESSMENT ||--|{ LEARNING_ASSESSMENT_RESULT : "assessment_id"
  LEARNING_ITEM ||--o{ LEARNING_ASSESSMENT_RESULT : "learning_item_id"
  LEARNING_ASSESSMENT_RESULT ||--o| LEARNING_ASSESSMENT_RESULT : "supersedes_result_id"

  LEARNING_SCOPE {
    uuid id PK
    uuid curriculum_entity_id FK
    text version
    text publication_status
    uuid source_id FK_nullable
    timestamptz created_at
    timestamptz published_at_nullable
  }

  LEARNING_SCOPE_NODE {
    uuid id PK
    uuid scope_id FK
    uuid parent_node_id FK_nullable
    uuid target_entity_id FK_nullable
    text label
    text node_type
    int sort_order
    numeric weight_nullable
    numeric required_mastery_nullable
    boolean mandatory
    text required_assessment_level_nullable
  }

  LEARNING_ENROLLMENT {
    uuid id PK
    uuid learner_entity_id FK
    uuid scope_id FK
    text status
    int priority_nullable
    timestamptz started_at_nullable
    timestamptz target_completion_at_nullable
    timestamptz completed_at_nullable
  }

  LEARNING_ITEM {
    uuid id PK
    uuid learner_entity_id FK
    uuid target_entity_id FK
    text status
    int priority_nullable
    numeric current_mastery_nullable
    text mastery_policy_version
    timestamptz last_assessed_at_nullable
    timestamptz next_review_at_nullable
  }

  LEARNING_ASSESSMENT {
    uuid id PK
    uuid learner_entity_id FK
    uuid evaluator_actor_id FK
    uuid recorded_by_actor_id FK
    timestamptz assessed_at
    timestamptz recorded_at
    text assessment_method
    jsonb evidence
    text evaluation_policy_version
    uuid source_id FK_nullable
  }

  LEARNING_ASSESSMENT_RESULT {
    uuid id PK
    uuid assessment_id FK
    uuid learning_item_id FK
    numeric score_nullable
    text difficulty_nullable
    text competence_level_nullable
    numeric mastery_after_at_recording_nullable
    text feedback_nullable
    jsonb evidence
    uuid supersedes_result_id FK_nullable
  }
```

`mastery_after` on a result means **estimate at recording time** (as-known-when-recorded),
not authoritative retrospective mastery. `current_mastery` is materialized from
full replay of active evidence.

**Logical join (not FK):** assessable `learning_scope_node.target_entity_id` =
`learning_item.target_entity_id` for the same learner when computing curriculum
metrics.

**Cardinalities (summary)**

| From | To | Card |
| --- | --- | --- |
| Scope | Nodes | 1:N |
| Node | Parent node (same scope) | N:0..1 |
| Scope | Enrollments | 1:N |
| Learner | Enrollments | 1:N |
| Learner | LearningItems | 1:N |
| Target entity | LearningItems | 1:N (one per learner) |
| Assessment | Results | 1:N |
| LearningItem | Results | 1:N |
| Result | Superseded result | 0..1 |

---

## 4. Proposed schemas and constraints (design — not applied)

Fields are proposed; exact SQL types may be refined at implementation GO.

### 4.1 `learning_scope`

- PK `id`
- FK `curriculum_entity_id` → `entity` **RESTRICT**
- `version` text NOT NULL
- `publication_status` ∈ {`draft`,`published`,`retired`}
- UNIQUE `(curriculum_entity_id, version)`
- **Immutability:** once `published`, structural mutation of nodes is rejected
  at prepare (except explicit “clone to new version”)
- Optional `source_id` → `source` SET NULL

### 4.2 `learning_scope_node`

- PK `id`
- FK `scope_id` → `learning_scope` CASCADE (draft scopes only in practice)
- FK `parent_node_id` → `learning_scope_node` NULL / RESTRICT
- FK `target_entity_id` → `entity` NULL / RESTRICT
- `node_type` ∈ {`group`,`target`,…} — **CHECK:** `node_type='target'` ⇒
  `target_entity_id IS NOT NULL`; `group` may be NULL
- CHECK: parent’s `scope_id` = child’s `scope_id` (trigger or deferred check)
- Cycle prevention: prepare-time DFS/path enum + DB trigger on parent change
- Indexes: `(scope_id, parent_node_id, sort_order)`, `(target_entity_id)`

### 4.1b Publication invariants (draft → published)

At publish time (prepare-validated, then immutable):

- Exactly **one root** (`parent_node_id IS NULL`)
- No cycles; no disconnected branches (every node reachable from root)
- ≥1 assessable target node
- Entire tree + weights + thresholds + mandatory flags become immutable

Concurrent structural edits on a draft scope: serialize with
`SELECT … FOR UPDATE` on the scope row.

### 4.3 `learning_enrollment`

- PK `id`
- FK `learner_entity_id` → `entity` RESTRICT
- FK `scope_id` → `learning_scope` RESTRICT (**published** only)
- `status` ∈ {`active`,`paused`,`completed`,`abandoned`,…}
- `readiness_policy_version` text NOT NULL (pinned at enroll / migrate)
- **UNIQUE (`learner_entity_id`, `scope_id`)** — one enrollment per scope version
- Partial unique: at most one `status='active'` per
  `(learner_entity_id, curriculum_entity_id)` (via scope join / exclusion)
- **Migration:** close prior enrollment (`completed`/`abandoned`); **insert** new
  enrollment for the new scope version — never UPDATE `scope_id` in place
- Indexes: `(learner_entity_id, status)`, `(scope_id)`

### 4.4 `learning_item`

- PK `id`
- FK `learner_entity_id`, `target_entity_id` → `entity` RESTRICT
- **UNIQUE (`learner_entity_id`, `target_entity_id`)**
- `current_mastery` NULL = **unknown** (not zero); CHECK 0–1 when not null
- `mastery_policy_version` text NOT NULL
- `updated_at` concurrency token for prepare/commit
- Indexes: `(learner_entity_id, next_review_at)`, `(target_entity_id)`

### 4.5 `learning_assessment`

- PK `id`
- FK `learner_entity_id` → `entity` RESTRICT
- FK `evaluator_actor_id` → `actor` RESTRICT (who judged)
- FK `recorded_by_actor_id` → `actor` RESTRICT (who wrote the record)
- `assessed_at` — when competence was evaluated (effective time)
- `recorded_at` — when AtlasSynapse received the evidence
- `assessment_method`, `evidence` JSONB, `evaluation_policy_version`
- **No ordinary hard delete**
- Append-only under normal ops

### 4.6 `learning_assessment_result`

- PK `id`
- FK `assessment_id` → `learning_assessment` (**no ordinary delete**; restrict)
- FK `learning_item_id` → `learning_item` RESTRICT
- **CHECK / prepare:** assessment.learner = learning_item.learner
- `score` observed in **[0,1]** (CHECK); NULL allowed only if non-scored evidence
- `mastery_after` = estimate **at recording time** (as-known-when-recorded),
  CHECK 0–1 when not null — **not** retrospective truth
- Optional `supersedes_result_id` → self; same learner+target; no cycles;
  at most one active (non-superseded) successor chain tip per superseded id
- Indexes: `(learning_item_id)`, `(assessment_id)`

### 4.7 Cross-cutting integrity

- All Learning mutations via prepare/commit ([ADR-012](adr/ADR-012-universal-prepare-commit.md))
- Entity delete/merge: **RESTRICT** while Learning FKs unresolved; prepare must
  offer reassignment / merge of LearningItems / cancel
- Personal Learning authz independent of public knowledge reads
- Idempotent source import for scopes (external ref on curriculum + version)

---

## 5. Ontology migration mapping (UUID-preserving)

**No production ontology changes in this design lock.** Implementation will
propose/apply via governed proposals + prepare/commit on a clone first.

### 5.1 Classes

| Existing (prod) | Action | Notes |
| --- | --- | --- |
| `PCAConcept` | **Retire as class** after per-entity reclassification | Do **not** blind-rename all → `Concept` |
| — | Add `Concept` | Abstract knowledge units |
| — | Add `Curriculum` | Reusable programme identity |
| `CurriculumSection` | **Refine** definition | Semantic subdivision; not every tree heading |
| — | Add `LearningObjective` | Assessable capability statements |
| — | Add `Certification` | Formal credential; ≠ curriculum |
| `Person`, `Skill` | Keep | |

**Reclassification heuristic (manual/assisted review):**

| Intrinsic nature | Prefer class |
| --- | --- |
| Principle / pattern / idea | `Concept` |
| Product / service / place / org | Existing ULKM class (`Thing` subtypes) |
| Explicit “be able to …” | `LearningObjective` |
| Exam / badge | `Certification` |
| Named curriculum programme | `Curriculum` |

Preserve entity UUIDs, aliases, external refs, and provenance.

### 5.2 Predicates

| Existing | v1 action |
| --- | --- |
| `coversConcept` | Prefer migrate qualifying edges → **`coversKnowledge`** |
| `mapsToPCAConcept` | Review case-by-case; map to `coversKnowledge` **only** if semantics match; else keep/rephrase — **do not silent-collapse** |
| `containsConcept` / `containsSection` | **Stop using as operational hierarchy**; migrate into `learning_scope_node`; retain historical statements as provenance if useful |
| — | Add `addressesKnowledge` (LearningObjective → Thing) |
| — | Add `requiresKnowledgeOf` (universal semantic prerequisite) |
| — | Add `preparesFor` (Curriculum → Certification) |
| `hasSkill` | Unchanged |

Curriculum-specific prerequisites: **deferred for v1** (see §11). Use ULKM
`requiresKnowledgeOf` only for genuine semantic prerequisites.

---

## 6. MCP / HTTP contract

### 6.1 MCP (agent + authoring)

| Tool | Purpose |
| --- | --- |
| `create_learning_scope` / `update_learning_scope_draft` | Draft programme versions |
| `upsert_learning_scope_node` | Draft tree edit (serialized per scope) |
| `publish_learning_scope` | Validate invariants; freeze tree+requirements |
| `clone_learning_scope_version` | New draft from published |
| `list_learning_scopes` / `get_learning_scope_tree` | Discovery |
| `enroll_learning_scope` | Create enrollment (published only) |
| `migrate_learning_enrollment` | Close prior + create new for newer version |
| `list_learning_enrollments` | Learner programmes |
| `upsert_learning_item` | Personal state without curriculum |
| `list_learning_items` | Queue / gaps / review |
| `record_learning_assessment` | Atomic session + results + mastery replay |
| `correct_learning_assessment_result` | Superseding correction (append-only) |
| `list_learning_assessments` | Lightweight history index (no evidence) |
| `get_learning_assessment` | Full assessment/result evidence and historical policy versions |
| `get_curriculum_progress` | Split coverage / mastery / scope vs curriculum readiness |
| `get_learning_mastery_as_of` | As-known-at vs retrospective (query params) |

### 6.2 HTTP

Prefix `/v1/learning/…` mirroring the above. Distinguish **learner**,
**evaluator**, and **recording actor**. Assess permission ≠ unrestricted history
read. Delegates follow U4-style allowlists.

---

## 7. Mastery update and aggregation (v1 — corrected)

### 7.1 Temporal fields

| Field | Meaning |
| --- | --- |
| `assessed_at` | When competence was evaluated (evidence effective time) |
| `recorded_at` | When AtlasSynapse received / recorded the evidence |
| `score` | Observed performance ∈ [0,1] |
| `mastery_after` on result | Estimate **produced at recording time** (as-known-when-recorded) |
| `current_mastery` on item | Materialized **retrospective** estimate from full active history |

**As-known-at T_record:** replay only evidence with `recorded_at ≤ T_record`.  
**Retrospective as-of T_assess:** replay active (non-superseded) evidence with
`assessed_at ≤ T_assess` using **current** correction state.

### 7.2 Deterministic current_mastery (mandatory)

`current_mastery` is a **pure function** of the complete **active** assessment
history for that LearningItem under a named `mastery_policy_version`.

**v1 algorithm (`v1_ema_replay`, α default 0.5):**

1. Collect active results for item `I` (exclude superseded; a result is active
   iff no other result points to it via `supersedes_result_id` in the active
   set — i.e. walk correction tips).
2. Sort by `(assessed_at ASC, assessment_id ASC, result_id ASC)`.
3. Start from **explicit initial state** = unknown (`NULL`), **never** from the
   previously stored `current_mastery`.
4. For each result with a non-null `score`:
   - If prior is unknown → `m = score`
   - Else `m = clamp(0, 1, α·score + (1−α)·prior)`
5. Set `I.current_mastery = m` after the last result (or NULL if no scored
   active evidence).

Prepare **computes** the full replay outcome (and optional per-result
`mastery_after` snapshot at recording for the **new** rows only). Commit
**verifies** AssumptionSet (item version, evidence set hash / counts) and
applies prepared values — **no semantic recalculation at commit**.

Late / out-of-order arrival: after insert, **replay entire history** again so
chronological and reverse-arrival commits converge to the same
`current_mastery`.

### 7.3 Duplicate targets in one scope

When the same `target_entity_id` appears on multiple assessable nodes:

- **Knowledge / mastery:** one LearningItem (dedup by target)
- **Mandatory:** true if **any** occurrence is mandatory
- **Required mastery:** **max** of non-null required_mastery among occurrences
- **Weight (completion):** **sum** of weights (default 1 each) unless publish
  policy sets `duplicate_weight_mode=max` on the scope — v1 default **sum**
- **Required assessment level:** most stringent (lexicographic enum order)

### 7.4 Completion and readiness

Calculated only. Unknown mastery is `NULL`, not zero.

Weights are the aggregated target weights from the enrolled scope
(`duplicate_weight_mode` sum or max). Let \(W\) be the sum of those weights.

| Metric | Denominator | Numerator / rule | Null / empty |
| --- | --- | --- | --- |
| `assessment_coverage_ratio` | \(W\) | Sum of weights whose current mastery is not NULL | \(W=0\) → `0` |
| `average_assessed_mastery` | Sum of assessed weights | \(\sum w_i m_i\) over assessed targets only | No assessed target → `null` |
| `demonstrated_mastery_ratio` | \(W\) | \(\sum w_i m_i\); unassessed contribute 0 demonstrated credit and keep stored NULL | \(W=0\) → `0` |
| `scope_ready` | n/a | Every mandatory target in the enrolled scope meets its threshold | Missing/unknown/below threshold → false |
| `curriculum_ready` | n/a | `scope_ready` **and** scope `curriculum_coverage=complete` | Partial scopes stay false even if every imported target is mastered |
| `completion_ratio` | compatibility | Legacy threshold-aware completion (unassessed skip; below required mastery earns 0; otherwise full or partial by mastery) | Prefer the split metrics |
| `ready` | compatibility | Alias of `scope_ready`, not certification readiness | |

A learner who masters every target in a partial imported section is `scope_ready`
for that section only. `curriculum_coverage` is a generic scope marker
(`partial` default, `complete` only when the scope is the full curriculum
boundary). It is not hardcoded to any named certification.

Pin `readiness_policy_version` on enrollment. Assessment retrieval returns
`evaluation_policy_version` from the assessment row and `mastery_policy_version`
snapshotted on each result. `mastery_policy_provenance=captured` means the
snapshot was written at apply time. `backfilled` means the version was copied
from the item during migration and is not apply-time historical certainty.

---

## 8. Concurrency and integrity test matrix

| ID | Scenario | Expected |
| --- | --- | --- |
| C1 | Concurrent assessments same item | Both preserved; mastery = replay(history); STALE on version clash |
| C2 | Upsert item + assess concurrent | No lost history |
| C4 | Enroll draft scope | Rejected |
| C5 | Mutate published scope / requirements | Prepare BLOCKED |
| C6 | Parent cross-scope | BLOCKED |
| C7 | Cycle in parent chain | BLOCKED |
| C8 | Target node without entity | BLOCKED |
| C9 | Cross-learner result | BLOCKED |
| C10 | Merge entities with two items | Explicit prepare strategy; unsafe → reject |
| C11 | Delete entity with Learning FKs | RESTRICT |
| C12 | Abandon enrollment | History retained |
| C13–C14 | Learn / assess without enrollment | Allowed |
| C15 | Idempotent scope import | No dup nodes |
| C16 | Duplicate targets | §7.3 rules |
| C17 | Unauthorized history read | Denied |
| C18 | Supersede result | Append-only; replay |
| C19 | Chronological vs reverse-arrival order | Same `current_mastery` |
| C20 | Late historical assessment | Replay converges |
| C21 | Correct old evidence after later assessments | Retrospective mastery updates; as-known-at preserved via recorded snapshots |
| C22 | As-known-at vs retrospective query | Distinct answers when corrections exist |
| C23 | Concurrent corrections | Both append; one STALE or serial success; no fork without supersession rules |
| C24 | Concurrent parent edits → cycle | Serialized; second blocked or STALE |
| C25 | Modify published requirements | BLOCKED |
| C26 | Enrollment migration | Prior closed; new row; old scope_id intact |
| C27 | Unknown vs demonstrated zero | NULL ≠ 0.0 |
| C28 | Unauthorized cross-learner assess/read | Denied |

---

## 9. PCA benchmark migration and validation plan

1. **Clone-only:** restore emergency / prod dump to isolated DB; never touch
   `atlas_synapse` production.
2. **Ontology pass:** inventory `PCAConcept` entities; propose class
   reassignments + `Curriculum` / `Certification` / `LearningObjective` where
   needed; UUID-preserving.
3. **Scope build:** create `learning_scope` for PCA v1 (published); migrate
   `contains*` hierarchy → `learning_scope_node` (groups vs targets).
4. **Coverage edges:** migrate qualifying `coversConcept` /
   carefully reviewed `mapsToPCAConcept` → `coversKnowledge`.
5. **Acceptance:** extend [next-pca-benchmark.md](next-pca-benchmark.md):
   - B2 imports into Learning scope tree completeness
   - Progress/readiness queries on enrolled learner fixture
   - Re-import idempotency for scope nodes
6. **Dogfood:** personal enrollment + a few assessments on clone; verify
   history and calculated metrics.
7. Production cutover of Learning remains **Milestone M** gated.

---

## 10. Mutations (prepare/commit)

- `UPSERT_LEARNING_SCOPE` / `PUBLISH_LEARNING_SCOPE` / `CLONE_LEARNING_SCOPE_VERSION`
- `UPSERT_LEARNING_SCOPE_NODE` (draft only; scope row locked)
- `UPSERT_LEARNING_ENROLLMENT` / `MIGRATE_LEARNING_ENROLLMENT` (close+create)
- `UPSERT_LEARNING_ITEM`
- `RECORD_LEARNING_ASSESSMENT` / `CORRECT_LEARNING_ASSESSMENT_RESULT`
  (prepare computes mastery replay; commit applies prepared mastery)

AssumptionSet: entity active, uniqueness, published immutability, learner
match, item version tokens, evidence-set fingerprint for replay, authorization.

---

## 11. Remaining design decisions

| ID | Topic | Locked for v1 |
| --- | --- | --- |
| L1 | Historical readiness storage | Reconstruct; no snapshot table |
| L2 | Entity merge | Explicit prepare strategy; reject unsafe. **History-preserving LearningItem merge deferred from v1** (never silently discard/reassign assessment history) |
| L8 | Durable catalog import | ULKM prepare/commit + batched Learning apply; source ≠ ULKM ≠ scope identities; no 1 prompt = 1 entity; no mechanical `coversKnowledge` for tree membership |
| L3 | Concurrent assessments | Full replay + item version token |
| L4 | Curriculum-specific prerequisites | **Deferred** — no JSON refs; ULKM `requiresKnowledgeOf` only |
| L5 | Active enrollments | ≤1 active per `(learner, curriculum)` |
| L6 | α default | `0.5` in `v1_ema_replay` |
| L7 | `mapsToKnowledge` | Not in v1 |

---

## 12. Acceptance checklist

- [x] Six tables + constraints + indexes  
- [x] Full-history mastery replay (order-independent)  
- [x] Prepare/commit ops + AssumptionSet  
- [x] MCP + HTTP authoring + consumption  
- [x] Ontology generalization on **clone only** — Concept/Curriculum/LearningObjective/Certification + coversKnowledge/requiresKnowledgeOf/addressesKnowledge/preparesFor applied; PCAConcept still 0 instances  
- [x] Tests C1–C28 (full matrix; C3 N/A) — [validation/milestone-l-validation.md](validation/milestone-l-validation.md)  
- [x] Personal authz (`learner:{entity_id}` / admin)  
- [x] Production untouched  
- [x] Clone restore + PCA/K8s import dogfood (isolated DB only)  
- [x] Durable catalog importer on fresh clone — [validation/milestone-l-remediation-validation.md](validation/milestone-l-remediation-validation.md)
- [x] SourceContentRevision question provenance accepted for v1 (Claim promotion deferred) — closure checks
- [x] Cross-source canonical reuse + interrupted-import recovery + concurrent import — [validation/milestone-l-closure.md](validation/milestone-l-closure.md)
- [x] Ontology revalidation regression investigated and test aligned to engine contracts
- [x] B/W/N remaining gaps **transferred to Milestone M** (not waived) — [validation/milestone-m-validation-plan.md](validation/milestone-m-validation-plan.md)

**Milestone L CLOSED.** **NO-GO for production** until Milestone M cutover acceptance.
