# B7 minimum source-update contract

**Date:** 2026-12-19  
**Status:** **Implemented provisionally** (security + independence invariants verified)  
**Owner:** [2026-12-18](milestone-m-owner-decisions-2026-12-18.md) · [2026-12-18d](milestone-m-owner-decisions-2026-12-18d.md) · [2026-12-19](milestone-m-owner-decisions-2026-12-19.md)  
**M4:** NOT AUTHORIZED  

## Four dimensions (keep separate)

| Dimension | Meaning |
| --- | --- |
| Proposition | What the statement asserts |
| Evidence | What supports it (`StatementEvidence`) |
| Authority | Which source exclusively manages *this* assertion row |
| Permission | Which authenticated actor may act for that source |

**Evidence ≠ authority. Claimed authority ≠ authenticated permission.**

## Authority representation (no new table)

```json
"metadata": {
  "source_authority": {
    "managing_source_id": "<uuid>",
    "kind": "exclusive"
  }
}
```

Actor↔source permission (minimum):

- **Default** (no `authorized_actor_ids` key): only `source.created_by_actor_id`
- **Explicit allow-list** (key present): *only* listed actor ids — creator access is revocable by omission from the list

Supplying `source_id` / `source_authority` in a request never grants permission by itself.
Ordinary `knowledge.write` actors cannot add themselves to `authorized_actor_ids`;
incidental metadata merges strip that key unless a manager applies it via governed ENSURE_SOURCE.

## Behaviour matrix

| Scenario | Result |
| --- | --- |
| Exclusive managed statement; actor authorized for that source | Governed supersede via `PlanSupersedeIntent.source_id` |
| Evidence-only / forged authority metadata | BLOCKED (`SOURCE_AUTHORITY_MISSING` / `SOURCE_PERMISSION_DENIED`) |
| Shared/ambiguous authority on **the same statement** | BLOCKED |
| Exclusive X + separate independent Y (MANY slot) | A may update X; Y untouched |
| Final-state cardinality / ontology conflict | BLOCK before READY |
| Exclusively managed + ordinary supersede/retract (no `source_id`) | **BLOCKED** (`SOURCE_AUTHORITY_REQUIRED`) — ownership of the original is checked |
| Unmanaged + ordinary supersede | Allowed; authority metadata stripped on replacement |
| Non-manager edits `authorized_actor_ids` | **BLOCKED** (`SOURCE_PERMISSION_DENIED`) |
| Permission or authority revoked between prepare and commit | STALE |

## Protection (catalog)

| Path | Behavior |
| --- | --- |
| Same version + same hash | `reused` |
| Same version + different hash | Fail closed |
| Cross-source name→external_ref link | OFF by default |
| LearningItems / assessments | Untouched |

## Tests

- `tests/test_b7_source_update_contract.py` — protection  
- `tests/test_b7_source_managed_supersede.py` — authority, permission, independence, ordinary-path block, registry self-grant block, creator revocation, races, revoke→STALE  
