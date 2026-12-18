# AtlasSynapse `next` — architecture contract

Design locked on integration branch `next`. **Documentation only in the initial
commit; implementation follows Milestones I–M.** Production remains on `main`
until cutover (Milestone M).

This document does **not** renumber historical Phase 0–15b. Those remain done.
New work uses **capability milestones I–M** ([roadmap.md](roadmap.md)).

## Product shape

| Capability | Question |
| --- | --- |
| ULKM (memory) | What do I know? |
| TimeEvents | What happened or is coming? |
| Learning | What should I learn / have I demonstrated? |
| Operations | What is AtlasSynapse doing / what was the outcome? |
| Notifications | What still requires attention? |
| MCP | How do agents interact with the above? |

Same product, repository, and knowledge model — stronger operational foundation.
Version branding (“v2”) is deferred until API/migration compatibility is known.

## Git strategy

| Branch | Role |
| --- | --- |
| `main` | Stable production baseline |
| `next` | Integration branch for this architecture |
| `feature/prepare-commit` | Milestone I (targets `next`) |
| `feature/operations` | Milestone J (targets `next`) |
| `feature/time-events` | Milestone K (targets `next`) |
| `feature/learning` | Milestone L (targets `next`) |

Features merge into `next`, not directly into `main`. Production fixes land on
`main` and are merged into `next` regularly. No second application, repository,
or database architecture.

## Priorities (migration / engineering)

1. Data integrity  
2. Architectural correctness and simplicity  
3. Functional MCP backward compatibility  
4. Performance  
5. Service availability during migration  

Downtime during cutover is acceptable. Prefer a **clean cutover** over dual
mutation engines or permanent feature flags in production.

**Incremental implementation ≠ incremental production deployment:** build and
test on `next` / clones; production cutover is a single controlled window.

## Universal mutation lifecycle (Milestone I)

See [ADR-012](adr/ADR-012-universal-prepare-commit.md).

```text
prepare (resolve · validate · allocate UUIDs · AssumptionSet)
  → READY immutable ExecutionPlan
commit(plan_id) (verify assumptions · atomic apply · audit)
```

- Commit never clarifies or reinterprets intent (`STALE` if assumptions break).
- AssumptionSet includes **negative** dependencies, uniqueness, cardinality
  neighborhoods, ontology markers, and extension unique keys.
- Verify + apply under the **same transaction** and appropriate locks.
- Direct MCP writes: ephemeral prepare+commit; `stage_changes`: durable prepare.

## Operations and notifications (Milestone J)

See [ADR-013](adr/ADR-013-operations-and-notifications.md).

- One PostgreSQL-backed mutation worker; no message brokers.
- `ACCEPTED` ≠ `READY` ≠ `COMMITTED`.
- Recovery: MCP disconnect, worker crash, abandoned leases, concurrent commit,
  ambiguous timeout → poll by id; idempotent retry.
- Notification inbox; ack tools; commit outcome + notification in **same txn**
  as knowledge writes.
- Push/webhooks later; not required for cutover.

## TimeEvents (Milestone K) — first functional extension

See [ADR-014](adr/ADR-014-ulkm-vs-operational-tables.md) (**revised 2026-12-18** —
supersedes the 1:1 ULKM Event extension draft).

TimeEvents are an **independent functional dimension**, not a mandatory
canonical ULKM entity and not a 1:1 extension row on `Event`.

| Concern | Store |
| --- | --- |
| Semantic event meaning / typed graph | ULKM `Event` + predicates (**optional**) |
| Calendar record (title, description, bounds, precision, audit) | Functional `time_event` (own PK) |
| “Concerns” link (N:N) | Functional `time_event_entity` (`time_event_id`, `entity_id`) |
| Statement validity / asserted_at | ULKM only (never as occurrence index) |

**Model invariants**

- N:N concerns links; **no** duplicated TimeEvent rows per entity.
- Association = untyped functional “concerns” (v1).
- **Asymmetric cardinality:** entity may have 0 TimeEvents; each TimeEvent
  must have **≥1** entity association at commit (orphans forbidden).
- ULKM `Event` is optional; any entity type may be associated.
- `time_event` is authoritative for occurrence, title, and description — not a
  ULKM projection; no auto-sync of titles.
- Entity hard-delete: **RESTRICT** while associations exist (resolve in prepare).
- TimeEvent hard-delete: cascade association rows only.
- Writes via prepare/commit; MCP + HTTP exposed.

**Queries:** temporal, by `entity_id`, and combined. Read path: functional
filter → TimeEvent (+ entity ids) → optional ULKM expansion.  
Observations are not auto-registered.

Precision: `year` | `month` | `day` | `datetime` with half-open bounds + GiST
range index (validate with query plans).

## Learning (Milestone L) — six-table functional domain

See [next-learning.md](next-learning.md) and [ADR-014](adr/ADR-014-ulkm-vs-operational-tables.md).

**Supersedes** the prior sketch that stored curriculum hierarchy / assessments
in ULKM and folded enrollment into `learning_item`.

| Concern | Store |
| --- | --- |
| Curriculum / concept / objective / certification **identity & meaning** | ULKM (generic classes; not PCA-specific) |
| Versioned programme boundary | Functional `learning_scope` |
| Parallel learning tree + requirements | Functional `learning_scope_node` |
| Programme participation | Functional `learning_enrollment` |
| Personal competence state `(learner, target)` | Functional `learning_item` |
| Assessment session + per-target history | `learning_assessment` + `learning_assessment_result` |

**Locked invariants (summary)**

- Six tables; Learning authoritative for hierarchy, requirements, enrollment,
  personal state, and assessment history.
- Objective-level mastery: `LearningObjective` as `target_entity_id` — no extra
  column; `UNIQUE (learner, target)`.
- Organizational nodes may lack ULKM refs; assessable nodes must reference ULKM.
- Items independent of enrollments; learning without curriculum supported.
- Published scopes immutable; enrollment pins a version.
- Hierarchy ≠ prerequisites; mastery ≠ completion ≠ readiness (latter two
  calculated).
- Append-only assessment evidence; atomic record of session + results + mastery.
- Prefer `coversKnowledge` in v1; migrate operational `contains*` into scope
  nodes; UUID-preserving reclassification of production `PCAConcept` instances.

### Source sync v1 (supports PCA; not an ETL platform)

**In scope:** stable external identifiers (`source_system` + catalog id),
idempotent imports, provenance, explicit source-managed updates, completeness
verification — including Learning scope tree import.

**Out of scope for v1:** scheduled sync, automatic removal reconciliation,
multi-authority conflict engines.

Matching an external reference does **not** grant authority to overwrite
independently asserted knowledge or personal Learning state.

### PCA pilot and permanent benchmark

GCP Professional Cloud Architect remains the first Learning pilot and permanent
benchmark ([next-pca-benchmark.md](next-pca-benchmark.md);
[next-learning.md](next-learning.md) §9). Hierarchy moves into
`learning_scope_node` after ontology generalization on a **clone**.

## Milestone H — knowledge ingestion (reassessment)

[knowledge-ingestion-v1.md](knowledge-ingestion-v1.md) remains the design for
**semantic compilation** (what becomes Statement vs Claim).

**Change:** after Milestone I, ingestion **must consume** the universal
prepare/commit engine. Effect execution must not remain a second mutation
philosophy. Extraction/resolution produce intents and candidates; prepare builds
READY plans; commit applies them. Independently READY components → **separate
atomic changesets**.

Invariant today that commits use `MutationRunner` + `assert_statement` evolves
to: commits use the universal commit applicator (which may still call the same
low-level write primitives under a closed plan).

## MCP contract sketch (additive)

| Tool | Milestone |
| --- | --- |
| `stage_changes` / `get_changeset` / `list_changesets` / `commit_changes` / `discard_changes` | I–J |
| `get_notifications` / `acknowledge_notifications` | J |
| `get_time_events` / `get_time_event_context` (+ thin upsert) | K |
| Learning scopes / enroll / items / assessments / progress | L — [next-learning.md](next-learning.md) §6 |

Preserve existing write tool **names** and primary fields where practical;
migrate internals.

## Explicit non-goals (this evolution)

- New application, repository, or database product  
- Permanent parallel mutation engine in production  
- Distributed Pub/Sub / broker platform  
- Full automated catalog reconciliation platform (v1)  
- Zero-downtime dual-run migration theater  

## Locked / default decisions

| ID | Topic | Decision |
| --- | --- | --- |
| **U1** | Execution vs commit policy | **Independent dimensions.** `execution_mode ∈ {sync, async}` and `commit_policy ∈ {explicit, auto}`. Authorized actors may submit `auto_commit=true` so prepare→READY→commit runs without a second consumer call. Clarifications/blockers stop the pipeline and emit notifications. Size does not dictate commit policy. |
| U2 | Job lease / heartbeat | Tuned with PCA bench (Milestone J) |
| U3 | `get_operation` vs `get_changeset` | One resource; alias allowed |
| **U4** | Notifications | Distinguish `initiated_by` (actor), `recipient` (who should be informed — e.g. owner Person or shared inbox principal), and `acknowledged_by`. Personal inbox must be readable by authorized assistants (e.g. Trim) regardless of which agent initiated the work. |
| U5 | TimeEvents write API | Thin upsert/delete of `time_event` + association set via auto prepare+commit; final state must keep ≥1 association (or delete the TimeEvent) |
| U6 | Plan storage | New `execution_plan*` tables; KI does not own the plan store |
| **U7** | Learning domain | Six functional tables (scope, node, enrollment, item, assessment, result); ULKM for identity/objectives only — [next-learning.md](next-learning.md) |

### Reuse (non-negotiable)

Prefer existing `operation_log`, `idempotency_record`, write-clarification
infrastructure, and low-level entity/statement/evidence mutation primitives
inside the commit applicator. Do not duplicate those responsibilities.

## Related ADRs

- [ADR-012](adr/ADR-012-universal-prepare-commit.md)  
- [ADR-013](adr/ADR-013-operations-and-notifications.md)  
- [ADR-014](adr/ADR-014-ulkm-vs-operational-tables.md)  

## Cutover

See [next-cutover.md](next-cutover.md).
