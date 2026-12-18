# Milestone L — Learning domain (design lock)

Status: **architecture locked** (2026-12-18). Schema implementation is
**conditional** on acceptance of this review. Branch: `feature/learning` →
`next`. **No production deploy / ontology mutation / DB migration until GO.**

This document **supersedes** the earlier thin-`learning_item` / ULKM-Assessment
sketch in prior `next-architecture.md` revisions.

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
    timestamptz assessed_at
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
    numeric mastery_after_nullable
    text feedback_nullable
    jsonb evidence
    uuid supersedes_result_id FK_nullable
  }
```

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

### 4.3 `learning_enrollment`

- PK `id`
- FK `learner_entity_id` → `entity` RESTRICT
- FK `scope_id` → `learning_scope` RESTRICT (published scopes)
- `status` ∈ {`active`,`paused`,`completed`,`abandoned`,…}
- UNIQUE optional soft: one **active** enrollment per `(learner, curriculum)` —
  **open:** allow multiple versions concurrently or forbid (see §11)
- Indexes: `(learner_entity_id, status)`, `(scope_id)`

### 4.4 `learning_item`

- PK `id`
- FK `learner_entity_id`, `target_entity_id` → `entity` RESTRICT
- **UNIQUE (`learner_entity_id`, `target_entity_id`)**
- `current_mastery` NULL = **unknown** (not zero)
- `mastery_policy_version` text NOT NULL
- Indexes: `(learner_entity_id, next_review_at)`, `(target_entity_id)`

### 4.5 `learning_assessment`

- PK `id`
- FK `learner_entity_id` → `entity` RESTRICT
- FK `evaluator_actor_id` → `actor` RESTRICT
- `assessed_at`, `assessment_method`, `evidence` JSONB,
  `evaluation_policy_version`
- Append-only under normal ops

### 4.6 `learning_assessment_result`

- PK `id`
- FK `assessment_id` → `learning_assessment` CASCADE
- FK `learning_item_id` → `learning_item` RESTRICT
- **CHECK / prepare:** assessment.learner = learning_item.learner
- `score` (observed), `mastery_after` (estimated), feedback, evidence JSONB
- Optional `supersedes_result_id` → self (correction chain)
- Indexes: `(learning_item_id, assessed via join)`, `(assessment_id)`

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

Scope-specific prerequisites: see §11 (not the tree; not necessarily
`requiresKnowledgeOf`).

---

## 6. MCP / HTTP contract proposal

### 6.1 MCP (agent surface, additive)

| Tool | Purpose |
| --- | --- |
| `list_learning_scopes` | List published scopes / versions |
| `get_learning_scope_tree` | Tree + requirements for a `scope_id` |
| `enroll_learning_scope` | Create/update enrollment (prepare/commit) |
| `list_learning_enrollments` | Learner’s programmes |
| `upsert_learning_item` | Personal state for a target (no curriculum required) |
| `list_learning_items` | Queue / gaps / review (`next_review_at`, unknown mastery) |
| `record_learning_assessment` | Atomic session + results + mastery updates |
| `list_learning_assessments` | History for learner / item |
| `get_curriculum_progress` | **Calculated** completion / readiness for enrollment |
| `migrate_learning_enrollment` | Explicit move to a newer published scope version |

Thin writes use auto prepare+commit; large scope imports use async + worker.

### 6.2 HTTP

Prefix `/v1/learning/…` mirroring the tools (scopes, enrollments, items,
assessments, progress). Personal resources require learner-scoped authorization
(owner / configured delegates — same pattern as notification inbox U4).

---

## 7. Mastery update and aggregation (v1 policy)

### 7.1 Observed vs estimated

| Field | Meaning |
| --- | --- |
| `learning_assessment_result.score` | Observed performance on that evaluation |
| `learning_assessment_result.mastery_after` | Estimated competence **after** applying policy |
| `learning_item.current_mastery` | Latest estimate (NULL = unknown) |

### 7.2 v1 update rule (deterministic, order-independent given inputs)

On commit of an assessment with results `R` for item `I`:

1. Sort results affecting `I` by `(assessed_at, assessment_id, result_id)`
   ascending (stable total order — **not** wall-clock commit arrival).
2. Starting from previous `current_mastery` (or unknown):
   - If unknown and first score present → set `mastery_after` per policy
     `v1_linear` (e.g. `mastery_after = score` for first observation).
   - Else `mastery_after = clamp(0,1, α·score + (1-α)·prior)` with α from
     `evaluation_policy_version` / `mastery_policy_version`.
3. Persist each `mastery_after` on the result; set `I.current_mastery` to the
   last result’s `mastery_after` in that total order among results in **this**
   commit plus any tie-break against concurrent commits via AssumptionSet on
   `I.updated_at` / version token.
4. Decay / forgetting: out of scope for v1 algorithm lock; `next_review_at`
   may be set heuristically without changing mastery.

**Corrections:** insert new result with `supersedes_result_id`; recompute
current mastery from the active (non-superseded) chain — do not UPDATE old
rows’ scores.

### 7.3 Curriculum completion (calculated)

Over assessable nodes in scope `S` for learner `L`:

- Join node.target → learning_item for L
- Mandatory nodes unmet if item missing, mastery unknown, or
  `mastery < required_mastery`
- Completion ratio: weighted satisfied / weighted assessable (weights default 1)
- **Dedup:** same `target_entity_id` appearing twice in `S` counts **once**
  toward knowledge, but mandatory flags on **any** occurrence still apply

### 7.4 Readiness (calculated)

Distinct from completion: e.g. all mandatory targets meet threshold **and**
minimum assessment level constraints. Policy version stored on enrollment or
read from scope metadata — **not** a stored mastery field.

### 7.5 Historical readiness

Requires: scope version id, calculation policy version, and mastery **as of**
time T. v1 approach:

- Reconstruct item mastery at T from assessment_result chain (`assessed_at ≤ T`,
  respecting supersession)
- Apply readiness formula for that scope + policy
- Optional later: snapshot table — **not** required for L v1 if reconstruction
  is tested

---

## 8. Concurrency and integrity test matrix

| ID | Scenario | Expected |
| --- | --- | --- |
| C1 | Two assessments commit concurrently on same item | Both sessions+results preserved; mastery = f(stable ordered inputs); STALE/retry if version token conflicts |
| C2 | Upsert item + assess same item concurrent | One COMMITTED, other STALE or serializable success without lost history |
| C3 | Remove last association analog — N/A | — |
| C4 | Enroll while scope publishes | Enrollment only to published; draft enroll rejected |
| C5 | Mutate published scope nodes | Prepare BLOCKED |
| C6 | Parent node cross-scope | Prepare BLOCKED |
| C7 | Cycle in parent chain | Prepare BLOCKED |
| C8 | Assessable node without target_entity_id | Prepare BLOCKED |
| C9 | Result learner ≠ assessment learner | Prepare BLOCKED |
| C10 | Merge entities with two LearningItems same learner | Prepare requires explicit merge/reassign of items+result FKs; no silent drop |
| C11 | Delete entity with Learning FKs | RESTRICT |
| C12 | Abandon enrollment | Items + assessment history retained |
| C13 | Personal learning without enrollment | Allowed |
| C14 | Assessment without enrollment | Allowed |
| C15 | Idempotent re-import scope source | Same scope version; no dup nodes |
| C16 | Duplicate target in tree | Progress dedups; mandatory still enforced |
| C17 | Authz: other actor reads learner items | Denied unless delegate |
| C18 | Supersede result | Old row intact; current mastery recomputed |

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

First-class plan ops (names indicative):

- `UPSERT_LEARNING_SCOPE` / `PUBLISH_LEARNING_SCOPE` / `CLONE_LEARNING_SCOPE_VERSION`
- `UPSERT_LEARNING_SCOPE_NODE` (draft only)
- `UPSERT_LEARNING_ENROLLMENT` / `MIGRATE_LEARNING_ENROLLMENT`
- `UPSERT_LEARNING_ITEM`
- `RECORD_LEARNING_ASSESSMENT` (session + N results + item mastery updates
  **one commit**)

AssumptionSet: entity active, uniqueness, published immutability, learner
match on results, item version tokens, authorization.

---

## 11. Remaining design decisions (explicit)

| ID | Topic | Recommendation for implementation GO |
| --- | --- | --- |
| L1 | Historical readiness storage | **v1:** reconstruct from results; snapshot table only if benchmarks fail |
| L2 | Entity merge of two LearningItems | Prepare must require explicit strategy: keep-A / keep-B / merge-history-into-survivor; never silent delete of results |
| L3 | Concurrent assessments | Stable order `(assessed_at, assessment_id, result_id)` + item version token; both preserved |
| L4 | Scope-specific prerequisites | **v1:** optional `learning_scope_edge` **deferred** — represent as scope-node metadata JSON `requires_node_ids[]` **or** ULKM `requiresKnowledgeOf` for universal only. Prefer **node metadata array** in v1 to avoid 7th table; promote to table if querying becomes hard |
| L5 | Multiple active enrollments per curriculum | Allow across versions; at most one `active` per `(learner, curriculum_entity_id)` unless overridden |
| L6 | Exact α / decay in mastery policy | Lock numeric defaults in implementation ADR note; keep versioned |
| L7 | `mapsToKnowledge` | **Not** introduced in v1; use `coversKnowledge` + case review |

**Seventh table:** not justified now. If L4 metadata proves insufficient for
prerequisite queries, add `learning_scope_prerequisite` later — not a blocker
for design acceptance.

---

## 12. Acceptance checklist (Milestone L implementation)

- [ ] Six tables + constraints + indexes as above  
- [ ] Prepare/commit ops + AssumptionSet  
- [ ] MCP + HTTP surfaces  
- [ ] Ontology generalization proposal applied on **clone**  
- [ ] PCA scope migration + benchmark cases  
- [ ] Test matrix C1–C18 green  
- [ ] Personal authz  
- [ ] Docs synced; production still untouched  

**GO for design lock. Conditional GO for coding after this review is accepted.
NO-GO for production.**
