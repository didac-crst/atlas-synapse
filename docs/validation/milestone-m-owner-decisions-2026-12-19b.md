# Owner decisions — 2026-12-19b (Option B remaining Phase 1)

**M4 production cutover:** NOT AUTHORIZED  
**Production MCP refresh:** NOT AUTHORIZED  
**B7:** provisionally complete — do not expand unless regression finds a defect  

## Classification (authoritative vs operational)

| Operation | Decision |
| --- | --- |
| Conflict dismiss | **Operational** — review status only |
| Conflict resolve (status-only) | **Operational** — current API only records resolution metadata; never mutates statements |
| Conflict resolution that asserts / corrects / retracts knowledge | **Prepare/commit** required; no silent canonical mutation |
| MQ diagnostic inspection | **Read-only / operational** |
| MQ repair of supersession edges | **Prepare/commit** — freeze exact changes at prepare; commit applies only |
| Nested `EntityInput` | Resolve identities and validate dependencies during prepare |
| Identity clarification | Resume via a **new** prepare/plan; never mutate an immutable READY plan |
| `MERGE_ENTITY` | Reject unsafe functional-history rewrites (Learning, TimeEvents, assessments, sources, external refs). ULKM statement endpoints remain the existing ADR-007 identity rewrite |

## Principle

Option B should simplify AtlasSynapse: keep specialized operational workflows, and require universal prepare/commit only for authoritative governed changes.

## Production

NO-GO
