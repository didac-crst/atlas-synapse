# Owner decisions — 2026-12-18d (B7 authority)

**M4 production cutover:** NOT AUTHORIZED  
**Production MCP refresh:** NOT AUTHORIZED (unchanged from 2026-12-18c)

## B7 verdict

Fail-closed catalogue protections are **accepted** (idempotent reimport, immutable version hash reject, LearningItem protection, name-link off by default).

That posture is **B7 protection, not B7 implementation**. B7 remains incomplete until an authorized source can update **its own managed assertions** safely via prepare/commit.

## Critical clarification

**Source evidence ≠ source authority.**

| Relationship | May source A update? |
| --- | --- |
| A exclusively manages the assertion | Yes — governed supersession |
| A only provides evidence | No |
| A manages it; independent assertion also exists | Only A’s contribution; independent must survive; shared/ambiguous → fail closed |
| Personal learning / assessment history | Never via source sync |

`statement_evidence.source_id`, entity `external_ref`, and identity match alone must **never** grant overwrite authority.

## Implementation direction (locked)

1. Represent assertion authority explicitly (prefer statement metadata / existing provenance; no new table unless schema cannot express exclusive management safely).  
2. Extend governed `SUPERSEDE_STATEMENT` with source-authority constraints — do **not** invent a parallel update engine.  
3. Prepare verifies authority, identity, competing contributions, replacement; freeze READY plan.  
4. Commit rechecks assumptions → atomic supersede or STALE / explicit conflict.  
5. Preserve immutable history and provenance.  
6. Never mutate LearningItems / assessments / published catalog versions via B7.  
7. Continue provenance plan ops, then land this minimum B7 path.
