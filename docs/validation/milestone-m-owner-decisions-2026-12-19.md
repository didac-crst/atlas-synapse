# Owner decisions — 2026-12-19 (B7 provisional closure)

**M4 production cutover:** NOT AUTHORIZED  
**Production MCP refresh:** NOT AUTHORIZED  

## B7 verdict

Design accepted **provisionally** as implemented, after verifying:

1. **Authority is granted, not self-declared** — actor↔source permission required to assign exclusive ownership and to supersede; forged metadata rejected; commit rechecks permission (revocation → STALE).  
2. **Independent assertions remain independent** — ambiguous ownership of *one* statement blocks; separate independent statement Y is preserved when source updates its own X (cardinality still gates final state).

## Authorization bypass follow-ups (same day) — verified

1. Ordinary `SUPERSEDE_STATEMENT` / retract without `source_id` **BLOCKED** (`SOURCE_AUTHORITY_REQUIRED`) when the original carries exclusive `source_authority`. Prepare, commit recheck, and legacy `StatementService` paths all gate on ownership of the original. Unmanaged ordinary supersede remains allowed.  
2. `authorized_actor_ids` protected: non-managers cannot self-grant via `ENSURE_SOURCE`; incidental `merge_source_metadata` strips the key unless `allow_permission_keys`. With an explicit allow-list, only listed actors manage the source — creator access is revocable by omission (not permanent via `created_by_actor_id`).

Regression: `tests/test_b7_source_managed_supersede.py` (ordinary-path block, unmanaged allowed, self-grant denied, creator revocation).

See [milestone-m-b7-contract.md](milestone-m-b7-contract.md).

## Continue

Phase 1 Option B: catalog_import now uses provenance plan ops; next remaining gaps are identity merge/alias and conflicts/MQ as inventoried. **Stop expanding B7.** No production action.
