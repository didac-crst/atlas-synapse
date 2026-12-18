# ADR-014: ULKM vs functional extensions and control-plane tables

Status: accepted (design locked on branch `next`; TimeEvents implemented;
**Learning six-table domain locked 2026-12-18** — see
[next-learning.md](../next-learning.md); L schema coding conditional on review
acceptance)

## Context

ADR-001 and the historical roadmap stop condition discourage SQL migrations for
new **semantic** concepts: ontology should evolve as data. That rule remains
correct for world knowledge.

The `next` architecture introduces **operational / functional** capabilities —
temporal occurrence records, learning programmes, durable mutation plans,
notification inboxes — that are not well served by encoding scheduler or
personal learning state as ordinary statements alone.

## Decision

1. **Semantic knowledge stays in ULKM** (entities, statements, ontology-as-data,
   provenance, claims). Examples: concepts, curricula-as-identity, learning
   objectives-as-meaning, certifications, events-as-meaning (ADR-005), personal
   world facts.
2. **Functional domains** may use dedicated tables that **reference** ULKM
   entities. They are **authoritative for their own domain fields**, not mere
   projections of ULKM. They must not duplicate **typed semantic relationships**
   or statement validity as a calendar/learning index.
3. **Control-plane** state (execution plans, jobs, notifications) uses dedicated
   tables; it is not knowledge and not provenance.
4. Discovery: query the functional domain first → entity ids → expand via ULKM
   when needed.
5. Functional + ULKM writes for one logical mutation share the **same prepare
   plan and commit transaction** ([ADR-012](ADR-012-universal-prepare-commit.md)).
6. Roadmap stop condition: semantic concepts must not require new SQL; functional
   and control-plane tables are allowed when ADR-reviewed.

### TimeEvents

Independent functional domain: `time_event` + `time_event_entity` (N:N,
TimeEvent requires ≥1 association). See prior sections in git history and
Milestone K implementation. Authoritative for occurrence, title, description,
and concerns links; ULKM remains authoritative for entity identity and typed
semantics.

### Learning (Milestone L) — six-table functional domain

**Supersedes** the earlier design that placed curriculum hierarchy and
assessments primarily in ULKM and collapsed enrollment into `learning_item`.

| Table | Authoritative for |
| --- | --- |
| `learning_scope` | Versioned programme boundary (anchored to ULKM curriculum entity) |
| `learning_scope_node` | Scope-specific tree, ordering, weights, mandatory/required mastery |
| `learning_enrollment` | Learner participation in a **specific** scope version |
| `learning_item` | Current personal competence state `(learner, target)` |
| `learning_assessment` | Historical evaluation session |
| `learning_assessment_result` | Per-target historical evidence / scores / mastery_after |

**Locked rules**

- Any suitable ULKM entity may be a learning target; `LearningObjective` is a
  ULKM entity addressed via `target_entity_id` (no separate objective FK column).
- `UNIQUE (learner_entity_id, target_entity_id)` on `learning_item`.
- LearningItems are independent of curricula/enrollments.
- Organizational scope nodes may omit ULKM refs; assessable nodes must reference
  ULKM.
- Scope nodes join items **logically** via shared ULKM target id (no direct FK
  item↔node).
- Hierarchy ≠ prerequisites.
- Published scopes are immutable; enrollment pins a version; migration is
  explicit.
- Unknown mastery ≠ 0; assessments/results append-only (corrections via
  supersession).
- Mastery, completion, and readiness are distinct; completion/readiness are
  **calculated**, not independently writable curriculum mastery scores.
- Ontology: generalize away from PCA-specific classes/predicates; prefer
  `coversKnowledge` in v1; migrate `contains*` operational hierarchy into
  scope nodes (UUID-preserving entity review — not blind PCAConcept→Concept).
- Mutations via prepare/commit; RESTRICT entity delete/merge while Learning
  refs unresolved; personal Learning authz independent of public knowledge.

Full schemas, ER diagram, MCP/HTTP, mastery policy, test matrix, PCA migration
plan, and open decisions: [next-learning.md](../next-learning.md).

## Consequences

- Functional domains (TimeEvents, Learning) share a pattern: ULKM backbone +
  authoritative extension tables + prepare/commit.
- ADR-005 unchanged for rich semantic Events.
- Production PCA-specific ontology requires a deliberate migration plan before
  Learning cutover; design lock does not mutate production.

## Related

- [ADR-001](ADR-001-stable-physical-schema.md)
- [ADR-005](ADR-005-rich-relationships-as-entities.md)
- [ADR-012](ADR-012-universal-prepare-commit.md)
- [next-architecture.md](../next-architecture.md)
- [next-learning.md](../next-learning.md)
