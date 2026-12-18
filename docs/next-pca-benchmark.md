# PCA curriculum — permanent benchmark and Learning pilot

The GCP Professional Cloud Architect (PCA) curriculum import is a **real**
dogfood workload used as:

1. Acceptance driver for Milestones I–J (bulk prepare/commit, async ops).  
2. First Learning pilot (Milestone L) under the **six-table** Learning domain
   ([next-learning.md](next-learning.md)) after ontology generalization on a
   clone — not the superseded ULKM-hierarchy sketch.  
3. Permanent regression, concurrency, and performance benchmark.

Exact fixture packaging (sanitized JSON path / content hash) is recorded when
the fixture is checked in during implementation. Approximate scale from
dogfooding:

| Element | Approx. count |
| --- | ---: |
| Concepts | 88 |
| Subsections | 22 |
| Sections | 6 |
| Case studies | 4 |
| Ontology nodes (catalog) | ~461 |
| Relationships | ~466 |
| Case→concept mappings | ~78 |
| Hierarchy statements (pilot batch) | ~199 |

## Architectural expectations

- Stable identity via **external references** (source namespace + catalog id),
  not unique display names alone (`GCP PCA` collisions).  
- Curriculum structure is reusable; personal learning state is separate.  
- Sync **v1**: idempotent import, provenance, explicit updates, completeness
  verification — not full automated reconciliation.  
- ChatGPT must not permanently orchestrate hundreds of timed-out batches;
  AtlasSynapse owns durable operation status.

## Required acceptance cases

| ID | Case |
| --- | --- |
| B1 | Prepare + commit ~199 hierarchy statements |
| B2 | Full PCA catalog import into `learning_scope` + nodes (Learning/sync v1) |
| B3 | MCP disconnect during prepare; status recoverable by id |
| B4 | Disconnect / timeout during commit; idempotent retry; no duplicate concepts |
| B5 | Re-import same source → no duplicate external-ref entities |
| B6 | Completeness check vs source JSON |
| B7 | Explicit source update preserves independently asserted / personal knowledge |
| B8 | Interrupted import resume without duplication |
| B9 | Benchmark prepare vs commit durations; establish sync vs async thresholds |
| B10 | Parallel client fan-out: backpressure or clear rejection (no silent overload) |
| W1 | Worker kill mid-prepare / mid-commit → recoverable; no partial ULKM+extension |
| W2 | Abandoned job / lease expiry detectable |
| W3 | Concurrent `commit_changes` on same plan → idempotent success semantics |
| N1 | Commit success implies completion notification in same txn |

## Investigation note

Dry-run success with execute timeout may stem from MCP/tunnel limits, DB/lock
contention, identity cost, response handling, or `MCP_MAX_INFLIGHT` write fan-out.
Async execution improves consumer reliability but must be paired with
measurement (Milestone J).

## Milestone J clone measurement (2026-12-18)

Isolated restore of emergency dump → local `atlas_synapse_pca_clone` (not
production) → Alembic `f8a9b0c1d2e3` → `e8f9a0b1c2d3` → B1-scale hierarchy
prepare+auto-commit → DROP clone. Script: `scripts/pca_bench_on_clone.sh`.

| Metric | Value |
| --- | ---: |
| Pre-migrate entities / statements | 1334 / 6017 |
| Hierarchy plan | 6 sections + 88 concepts + 199 `relatedTo` |
| Result | `COMMITTED`, 293 client ids mapped |
| Elapsed (prepare+commit) | ~14.6 s |
| Post entities / statements | 1428 / 6216 |
| Production | Untouched (`atlas_synapse` still `f8a9b0c1d2e3`) |
