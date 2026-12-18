# ADR-012: Universal prepare/commit mutation lifecycle

Status: accepted (design locked on branch `next`; implementation pending)

## Context

AtlasSynapse historically combines semantic resolution and persistence in a
single execute path (`MutationRunner`, `assert_statement`, `assert_batch`,
dry-run savepoints, knowledge-ingestion effect execution). Dry-run previews and
write clarifications are useful but do not yield a durable, decision-closed plan
that can be committed after MCP disconnects or worker restarts.

Dogfooding (including large curriculum imports) showed that validation success
does not guarantee reliable execution when the consumer connection times out or
fans out parallel writes.

## Decision

All knowledge-plane and functional-extension writes follow one lifecycle:

```text
prepare → READY ExecutionPlan → commit(plan_id)
```

1. **Prepare** performs all semantic and business decisions: identity resolution,
   ontology validation, duplicates/contradictions, dependencies, permissions,
   pre-allocation of UUIDs, and capture of an **AssumptionSet** (including
   **negative** dependencies such as “entity X does not exist”).
2. **READY** plans are immutable. Commit accepts only a plan identifier (plus
   auth). It must not accept new mutation instructions or reinterpret intent.
3. **Commit** re-validates the AssumptionSet and applies the plan in **one**
   database transaction with appropriate locking. Outcomes:
   `SUCCEEDED` | `STALE` | `UNAUTHORIZED` | `FAILED`. Commit never returns
   `CLARIFY`.
4. **Durability:** durable preparation for explicit staging; ephemeral
   preparation for small automatic prepare+commit paths — **same engine**.
5. **IDs:** UUIDs for entities, statements, and extension rows are
   **pre-allocated during prepare**.
6. Independently committable ingestion components are **separate atomic
   changesets**.
7. Functional-extension upserts are **first-class plan operations** in the same
   commit transaction as ULKM writes.
8. There is **one** mutation engine in production after cutover — no permanent
   parallel writer, no long-lived dual-run compatibility layer.
9. **Execution mode and commit policy are independent:**
   `execution_mode ∈ {sync, async}` and `commit_policy ∈ {explicit, auto}`.
   Authorized callers may set `auto_commit=true` so prepare→READY→commit
   completes without a second call. Size does not dictate policy. Clarifications
   or blockers halt the pipeline (no silent partial commit) and surface via
   operations/notifications.
10. Commit applicator **reuses** existing low-level mutation primitives,
    `operation_log`, and idempotency mechanisms rather than duplicating them.

Dry-run and optional human approval remain **orthogonal** to prepare/commit.

## Consequences

- Milestone H (knowledge ingestion) becomes an **intent producer** into this
  engine; it must not retain a competing commit semantics after Milestone I.
- Existing MCP write tools keep their contracts where possible; internals migrate
  to prepare/commit.
- Implementation requires PostgreSQL integration tests for AssumptionSet races,
  atomicity, idempotent commit, and worker crash recovery (see Milestone J).

## Related

- [ADR-002](ADR-002-knowledge-and-ontology-planes.md) — knowledge vs ontology planes
- [ADR-014](ADR-014-ulkm-vs-operational-tables.md) — ULKM vs operational tables
- [next-architecture.md](../next-architecture.md)
