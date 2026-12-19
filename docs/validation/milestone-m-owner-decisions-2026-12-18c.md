# Owner decisions — 2026-12-18c (Phase 1 + MCP canary)

**M4 production cutover:** NOT AUTHORIZED  
**Production-facing MCP image refresh:** NOT AUTHORIZED  

## Decisions

| Topic | Decision |
| --- | --- |
| Phase 1 engine work | **GO** — continue supersede/retract parity, provenance, B7, governed ontology apply |
| Isolated MCP canary | **GO** — separate container/endpoint, clone DB only, distinct actor credentials; expose legacy + `stage_changes`/`commit_changes` |
| Refresh existing ChatGPT/production MCP image | **NO-GO** until replacement engine passes full parity and image is reproducible |
| Legacy tool removal | **Do not remove** until after canary validation + explicit owner authorization for live refresh |
| Live ChatGPT-facing MCP refresh | Requires **separate explicit owner authorization** after parity validation |
| Priority order | Correctness first → consumer compatibility second → production deployment last |

## Additional invariants (required)

1. Concurrent corrections of the same statement cannot both succeed (loser → STALE / blocked).  
2. Retractions are idempotent and preserve immutable history.  
3. Operation audit and committed mutations remain transactionally consistent; a failed transaction must never appear as SUCCESS/`COMMITTED` in `operation_log`.  
4. Commit introduces no new semantic decisions (prepare decides; commit verifies + applies).

## Connector note

The 22-vs-31 tool discrepancy is explained by the **stale running MCP image** (2026-12-01), not missing workspace features. Early validation of new tools must use the **isolated canary**, not a production MCP restart.
