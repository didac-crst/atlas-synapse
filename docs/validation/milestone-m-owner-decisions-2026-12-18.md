# Owner decisions — post M1–M3 (2026-12-18)

**M4 production cutover:** **NOT AUTHORIZED (NO-GO)**

## Decisions

| # | Topic | Decision |
| --- | --- | --- |
| 1 | Dual mutation engines | **Eliminate.** Prefer **Option B — clean break**: migrate consumers to prepare/commit tools; remove independent `MutationRunner` write path and legacy write MCP/HTTP surfaces once coverage is complete. Compatibility wrappers (Option A) are **not** the target end state. |
| 2 | B7 | **Do not waive.** Implement minimum safe explicit source-update contract; or disable incomplete update paths entirely. No silent overwrite. |
| 3 | Release candidate | Immutable Git tag + image digest + re-run suites on that exact candidate before any GO. |
| 4 | M3 gaps | Verify PG/Timescale equivalence; rehearse real API/MCP/worker start against migrated clone; rehearse previous image + DB restore; fix cutover order (stage image → migrate → start app). |

## Option B conditions

1. Inventory every legacy write tool and consumer.  
2. Ensure prepare/commit can perform every required governed operation.  
3. Implement missing capabilities in the universal engine.  
4. Update assistants/integrations.  
5. Remove legacy write interfaces and independent MutationRunner authorization.  
6. Validate on production clone before a single controlled cutover (still requires separate owner GO).

## Frozen

Architecture and functional domains remain frozen. This work is integrity and compatibility correction only.

## Deferred (unchanged)

History-preserving Learning merges; question-level Claim promotion; full sync platform; automatic deletion reconciliation; multi-authority conflict engines.

## Follow-up decisions (same day)

See [milestone-m-owner-decisions-2026-12-18b.md](milestone-m-owner-decisions-2026-12-18b.md) for ontology draft vs apply, feedback classification, Trim verification requirement, and prepare/commit parity rules (block invalid canonical asserts; no MQ semantic expansion in commit).
