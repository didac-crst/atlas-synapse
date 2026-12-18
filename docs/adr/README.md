# Architecture decision records

ADRs record durable architecture decisions and deviations from the baseline. New implementation choices that change boundaries, invariants, schema semantics, or operational authority require an ADR before or alongside implementation.

| ADR | Title | Status |
| --- | --- | --- |
| [001](ADR-001-stable-physical-schema.md) | Stable physical schema with evolving semantic ontology | accepted |
| [002](ADR-002-knowledge-and-ontology-planes.md) | Knowledge vs ontology planes | accepted |
| [003](ADR-003-append-supersede-retract.md) | Append / supersede / retract | accepted |
| [004](ADR-004-subject-predicate-object.md) | Subject–predicate–object | accepted |
| [005](ADR-005-rich-relationships-as-entities.md) | Rich relationships as entities | accepted |
| [006](ADR-006-deterministic-validation-before-review.md) | Deterministic validation before review | accepted |
| [007](ADR-007-no-automatic-entity-merges.md) | No automatic entity merges | accepted |
| [008](ADR-008-provenance-first-class.md) | Provenance first-class | accepted |
| [009](ADR-009-embeddings-derived.md) | Embeddings derived | accepted |
| [010](ADR-010-semantic-mcp-not-sql.md) | Semantic MCP, not SQL | accepted |
| [011](ADR-011-python-postgresql-technology-baseline.md) | Python / PostgreSQL baseline | accepted |
| [012](ADR-012-universal-prepare-commit.md) | Universal prepare/commit mutation lifecycle | accepted (design; impl on `next`) |
| [013](ADR-013-operations-and-notifications.md) | Durable operations and notifications | accepted (design; impl on `next`) |
| [014](ADR-014-ulkm-vs-operational-tables.md) | ULKM vs functional extensions / control-plane tables | accepted (TimeEvents K done; Learning six-table L locked — [next-learning.md](../next-learning.md)) |

Contract overview for milestones I–M: [next-architecture.md](../next-architecture.md).
