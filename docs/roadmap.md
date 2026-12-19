# Development roadmap

## Phase 0 — Repository and architectural skeleton

Status: Done.

Establish the Python project, PostgreSQL development environment, migration framework, configuration, logging, health checks, CI, documentation, ADRs, and package boundaries.

Exit: PostgreSQL starts locally and live/readiness endpoints are defined. No semantic functionality is required.

## Phase 1 — Stable physical data model

Status: Done.

Implement the complete v1 schema, foreign keys, checks, indexes, initial migration, and deterministic core ontology seed.

## Phase 2 — Knowledge-plane core

Status: Done.

Implement actors, entity creation and typing, aliases, external references, identity resolution, normalization, assertion, duplicate detection, and the first read/write MCP tools.

## Phase 3 — Provenance and memory quality

Status: Done.

Implement sources, evidence, source deduplication, evidence retrieval, and statement explanation.

Evidence retrieval is provided by `explain_statement` (source, excerpt, locator, assertion/observation times). A separate evidence list/get endpoint remains optional.

## Phase 4 — Temporal knowledge and history

Status: Done.

Implement validity intervals, assertion/observation semantics, supersession, retraction, and timelines.

## Phase 5 — Idempotency and operational hardening

Status: Done.

Implement operation logs, request/trace IDs, typed errors, retry classification, transaction wrappers, and payload redaction.

Knowledge-plane mutations (entity create, statement assert/supersede/retract, source ensure, evidence add) go through the audited `MutationRunner` path.

Phases 3–5 were delivered together as one milestone: auditable, temporal, retry-safe statements.

## Phase 6 — Conflicts and ambiguity

Status: Done.

Implement conservative conflict detection, ambiguity results, explicit entity merging, and conflict retrieval.

Overlapping cardinality-one statements coexist with recorded conflict metadata. `find_conflicts`, resolve/dismiss, and explicit `merge_entity` preserve history without automatic retraction or merging.

## Phase 7 — Rich events and relationship contexts

Status: Done.

Prove that Employment, Residence, MoveEvent, ProjectParticipation, ExperimentRun, Decision, and Observation can be represented as entities and statements without domain-specific SQL tables.

## Phase 8 — Batch ingestion

Status: Done.

Implement `ingestion_batch`, `assert_batch`, preloading, bounded query behavior, and atomic batch handling.

`assert_batch` returns created, reused, ambiguous, rejected, and ontology-required results explicitly.

## Phase 9 — Ontology read plane

Status: Done.

Implement ontology lookup, search, context, aliases, and inheritance traversal.

Phases 6–9 were delivered together as Milestone B: semantic graph memory.

## Phase 10 — Governed ontology proposals

Status: Done.

Implement proposals, deterministic gates, gate results, changes, revision control, and proposal tools.

## Phase 11 — Semantic review adapter

Status: Done.

Add provider-neutral semantic review interfaces with mock and disabled implementations. The reviewer never mutates the database or bypasses deterministic validation.

## Phase 12 — Optional semantic similarity

Status: Done.

Add optional embeddings with a provider interface and JSONB vector storage. `pgvector` is not required. Embeddings never determine truth, identity, or acceptance.

## Phase 13 — Retrieval and LLM observability

Status: Done.

Implement database-backed retrieval with transparent ranking signals, and durable `llm_call_log` observability for provider calls (separate from `operation_log`; one begin/complete row per call). Retrieval must work without an LLM or vector provider. Every semantic-review call must be measurable.

## Phase 14 — Production readiness

Status: Done.

Package the application for deployment before connecting real users or agents:

- Docker image and Compose `api` / `migrate` (and optional `mcp`) services
- Production configuration and secret fail-closed checks
- HTTP authentication boundary for non-health routes
- Migration job behavior separate from API startup
- Real MCP stdio transport over thin tool adapters
- Backup/restore, TLS/proxy, and observability documentation
- Deployment smoke tests and a committed dependency lockfile

## Phase 15a — Agent feedback channel

Status: Done.

Add a first-class `agent_feedback` channel for dogfooding: agents report quality observations via MCP/HTTP without conflating them with `operation_log`, `llm_call_log`, or ontology proposals. Include fingerprint dedupe for open rows, redacted context, and admin list/resolve.

## Phase 15b — Admin inspection APIs

Status: Done.

Expose read-only `/v1/admin/*` HTTP inspection over `operation_log`, `llm_call_log`, `agent_feedback`, `ontology_proposal`, `conflict`, and `ingestion_batch`, plus cross-domain SQL aggregates. Metadata-first list projections, deterministic pagination, `X-Admin-Token` auth. No UI, no MCP admin tools, no mutations, no ingestion policy.

## Post-15b capability milestones (delivered)

The original numbered phases stop at 15b. Subsequent work is tracked as
**capability milestones** with PR references for implementation history:

| Capability | PR / notes |
| --- | --- |
| Identity-resolution layer + semantic review (shadow adjudication) | #11 |
| Source-content revisions and content hashing | #11 |
| Server-owned assert-by-name / identity on statement writes | #12, landed via #15 |
| Full-path dry-run mutation previews (savepoint rollback) | #13, landed via #15 |
| Resumable write/identity clarification handles | #14, landed via #15 |
| Mutation result envelopes (`return_mode`, effective_state, correct_statement) | #15 |
| MCP agent surfaces, concurrent dispatch, latency diagnosis | #15 |
| Hybrid retrieval v1 + frozen gold-set regression benchmark | #15 |

Phases 0–15b above remain the historical archive of the original roadmap.

## Capability milestones (continued)

Historical phases 0–15b and milestones A–G remain **done** (archive above).
Further work continues as **capability milestones** — do not reuse “Phase 0”
as a global roadmap number for new architecture work.

Integration development for milestones I–M happens on branch **`next`**
([next-architecture.md](next-architecture.md)). Production stays on **`main`**
until Milestone M cutover.

| Milestone | Capability | Status |
| --- | --- | --- |
| **H** | Governed knowledge ingestion | Design locked; **reassessed** — must consume universal prepare/commit (I); not a competing execution path. Contract: [knowledge-ingestion-v1.md](knowledge-ingestion-v1.md) |
| **I** | Universal mutation lifecycle (prepare / commit / AssumptionSet) | Implemented on `next` — [ADR-012](adr/ADR-012-universal-prepare-commit.md) |
| **J** | Durable operations, single worker, notifications inbox | Implemented on `next` — [ADR-013](adr/ADR-013-operations-and-notifications.md) |
| **K** | TimeEvents (N:N, min 1 association) | Implemented on `feature/time-events` — [ADR-014](adr/ADR-014-ulkm-vs-operational-tables.md) |
| **L** | Learning six-table domain (PCA pilot; sync v1) | **CLOSED** ([validation/milestone-l-closure.md](validation/milestone-l-closure.md)); durable ingestion + closure checks; **NO-GO prod** until M |
| **M** | System validation and cutover (M1–M4) | **M4 NO-GO** — owner requires Option B mutation clean-break, B7 minimum, RC tag, deploy rehearsal ([decisions](validation/milestone-m-owner-decisions-2026-12-18.md)) |

Suggested feature branches (merge into `next`, not `main`):
`feature/prepare-commit`, `feature/operations`, `feature/time-events`,
`feature/learning`.

Implementation order on `next`: **I → J → migrate existing writes → K → L
(PCA) → M**. Full automated source reconciliation is **not** required to start
Learning; sync v1 = external ids, idempotent import, provenance, explicit
updates, completeness ([next-pca-benchmark.md](next-pca-benchmark.md)).

Prefer evidence from observed failure modes over speculative automation.
Optional UI / advanced retrieval remain demand-driven as before.

## Milestones (historical + planned)

- Milestone A: phases 0–5, usable deterministic memory. — Done.
- Milestone B: phases 6–9, semantic graph memory. — Done.
- Milestone C: phases 10–12, governed ontology evolution. — Done.
- Milestone D: phase 13 retrieval/LLM observability. — Done.
- Milestone E: phase 14 production readiness. — Done.
- Milestone F: phases 15a–15b feedback + admin inspection. — Done.
- Milestone G: post-15b identity, dry-run, clarification, MCP surfaces, hybrid retrieval (#11–#15). — Done.
- Milestone H: governed knowledge ingestion — Design locked; integrate via Milestone I engine.
- Milestone I: universal mutation lifecycle — Implemented (`next`).
- Milestone J: durable operations and notifications — Implemented (`next`).
- Milestone K: TimeEvents (N:N, ≥1 association) — Implemented (`feature/time-events` → `next`).
- Milestone L: Learning — **CLOSED**; Milestone M owns B/W/N + cutover; NO-GO prod.
- Milestone M: system validation and cutover — M1–M3 done; M4 readiness filed; production not authorized.

## Stop conditions

Pause feature work for architecture review if:

- **semantic** concepts would require new SQL tables or MCP-driven DDL
  (ontology must evolve as data — [ADR-001](adr/ADR-001-stable-physical-schema.md));
- LLM calls enter routine knowledge writes;
- agents bypass ontology proposals;
- provenance becomes incomplete;
- hard deletes become ordinary;
- embeddings become required for correctness;
- conflicts destroy alternatives;
- MCP accumulates business logic;
- a **second permanent mutation engine** or parallel knowledge database appears.

**Clarification ([ADR-014](adr/ADR-014-ulkm-vs-operational-tables.md)):** semantic
knowledge remains in ULKM. Dedicated indexed tables are allowed for
**functional extensions** (e.g. TimeEvents discovery, learning review queues)
and **control-plane** operational state (execution plans, notifications), when
ADR-reviewed and kept free of duplicated canonical meaning.
