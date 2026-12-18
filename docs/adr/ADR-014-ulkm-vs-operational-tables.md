# ADR-014: ULKM vs functional extensions and control-plane tables

Status: accepted (design locked on branch `next`; implementation pending)

## Context

ADR-001 and the historical roadmap stop condition discourage SQL migrations for
new **semantic** concepts: ontology should evolve as data. That rule remains
correct for world knowledge.

The `next` architecture introduces **operational** capabilities — temporal
discovery indexes, learning review queues, durable mutation plans, notification
inboxes — that are not well served by encoding scheduler/queue state as ordinary
statements alone.

## Decision

1. **Semantic knowledge stays in ULKM** (entities, statements, ontology-as-data,
   provenance, claims). Examples: concepts, curricula, events-as-meaning,
   assessments-as-evidence, personal facts.
2. **Functional extensions** may use dedicated indexed tables that **reference**
   entities (`entity_id`) for operational discovery and lifecycle (e.g.
   `time_event` bounds+precision, `learning_item` next_review/priority). They
   must not become a second copy of canonical meaning (titles, graph edges,
   mastery scores on Concept rows).
3. **Control-plane** state (execution plans, jobs, notifications, clarifications)
   uses dedicated tables; it is not knowledge and not provenance.
4. MCP discovery for extensions: query the extension/index first → small set of
   entity ids → expand context via ULKM. No full-graph LLM discovery for
   “what should I learn today?”
5. Extension and ULKM writes for one logical mutation share the **same prepare
   plan and commit transaction** ([ADR-012](ADR-012-universal-prepare-commit.md)).
6. Roadmap stop condition is clarified:

   > Pause for architecture review if **semantic** concepts require new SQL
   > tables or DDL via MCP. Dedicated tables for **functional extensions** and
   > **control-plane operations** are allowed when justified, reviewed by ADR,
   > and kept free of duplicated canonical knowledge.

ADR-001’s “stable physical schema” continues to mean: do not proliferate
domain-specific knowledge tables (CRM-style). It does not forbid carefully
bounded operational schemas.

## Consequences

- TimeEvents and Learning are modules on ULKM + thin extensions — not separate
  apps or databases.
- Source sync v1 uses existing external references and provenance; it is not a
  full ETL platform (see [next-architecture.md](../next-architecture.md)).

## Related

- [ADR-001](ADR-001-stable-physical-schema.md)
- [ADR-005](ADR-005-rich-relationships-as-entities.md)
- [ADR-012](ADR-012-universal-prepare-commit.md)
