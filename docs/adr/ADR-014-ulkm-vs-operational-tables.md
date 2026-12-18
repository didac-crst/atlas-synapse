# ADR-014: ULKM vs functional extensions and control-plane tables

Status: accepted (design locked on branch `next`; TimeEvents N:N with
**asymmetric minimum cardinality** locked 2026-12-18; Milestone K implementation
on `feature/time-events`)

## Context

ADR-001 and the historical roadmap stop condition discourage SQL migrations for
new **semantic** concepts: ontology should evolve as data. That rule remains
correct for world knowledge.

The `next` architecture introduces **operational / functional** capabilities —
temporal occurrence records, learning review queues, durable mutation plans,
notification inboxes — that are not well served by encoding scheduler or
calendar state as ordinary statements alone.

An earlier draft treated TimeEvents as a **1:1 extension row** on a canonical
ULKM `Event` entity. That is **superseded**. A later draft allowed orphan
TimeEvents (zero associations); that is also **superseded**.

## Decision

1. **Semantic knowledge stays in ULKM** (entities, statements, ontology-as-data,
   provenance, claims). Examples: concepts, curricula, **events-as-meaning**
   (ADR-005), assessments, personal facts.
2. **Functional domains** may use dedicated tables that **reference** ULKM
   entities. They are **authoritative for their own domain fields**, not mere
   projections or “index display” of ULKM. They must not duplicate **typed
   semantic relationships** or statement validity as a calendar index.
3. **Control-plane** state (execution plans, jobs, notifications) uses dedicated
   tables; it is not knowledge and not provenance.
4. Discovery: query the functional domain first → entity / TimeEvent ids →
   expand via ULKM when needed.
5. Functional + ULKM writes for one logical mutation share the **same prepare
   plan and commit transaction** ([ADR-012](ADR-012-universal-prepare-commit.md)).
6. Roadmap stop condition: semantic concepts must not require new SQL; functional
   and control-plane tables are allowed when ADR-reviewed.

### TimeEvents — independent functional domain (N:N)

TimeEvents are **not** a new category of semantic entities and **not** a
mandatory ULKM `Event`. AtlasSynapse remains a knowledge system: every TimeEvent
is anchored in the knowledge graph via ≥1 association.

| Information | Authoritative source |
| --- | --- |
| Occurrence + temporal bounds + precision | `time_event` |
| TimeEvent title and description | `time_event` (original functional data; may not exist in ULKM) |
| Entity identity and properties | ULKM |
| Typed semantic relationships | ULKM |
| Event↔entity “concerns” links | `time_event_entity` |

**No automatic synchronization** between TimeEvent title/description and ULKM
entity names or Event statements.

**Tables**

- **`time_event`**: independent UUID PK; title; description; precision
  (`year`|`month`|`day`|`datetime`); half-open normalized bounds; functional
  audit (created/updated, actors); optional `source_id`.
- **`time_event_entity`**: `(time_event_id, entity_id)` composite PK; FKs;
  association = untyped **concerns** (v1).

**Cardinality (asymmetric)**

| Object | Minimum | Maximum |
| --- | ---: | ---: |
| ULKM entity → TimeEvents | 0 | N |
| TimeEvent → entities | **1** | N |

Invariant holds at **transaction completion**. Prepare validates the final
intended association set. Creating entity + TimeEvent + associations in one
changeset is supported. Removing the last association is forbidden unless the
same changeset replaces it or deletes the TimeEvent. Concurrent association
removals must not produce an orphan (prepare AssumptionSet + deferred DB
trigger).

**Deletion**

- Hard-delete **entity** while associations exist → **RESTRICT**; prepare must
  surface dependencies (remove / reassign associations, or cancel).
- Hard-delete **TimeEvent** → cascade association rows only.

**Indexing**

- Temporal overlap via PostgreSQL range + GiST (validate with `EXPLAIN`).
- Association traversal both directions; avoid redundant indexes already covered
  by the composite PK.

**Mutations**

- First-class prepare/commit plan ops; AssumptionSet includes association
  existence, entity lifecycle, and concurrency markers.
- MCP + HTTP: query + thin upsert/delete via auto prepare+commit (U5).

**Entry points**

| Entry | Example |
| --- | --- |
| Temporal | What happened last week? |
| Entity | What happened concerning Palanoria? |
| Combined | What happened concerning Airbus this month? |

Observations are not auto-registered on the calendar domain.

## Consequences

- Functional domains (TimeEvents, later Learning) connect to a common ULKM
  backbone without forcing every fact into statements.
- ADR-005 unchanged for rich semantic Events.
- Learning may choose a different row shape in Milestone L; TimeEvents N:N with
  min-1 association is the precedent for “anchored functional domain.”

## Related

- [ADR-001](ADR-001-stable-physical-schema.md)
- [ADR-005](ADR-005-rich-relationships-as-entities.md)
- [ADR-012](ADR-012-universal-prepare-commit.md)
- [next-architecture.md](../next-architecture.md)
