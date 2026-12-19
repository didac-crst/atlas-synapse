# Phase 3 report — isolated MCP canary and consumer migration

**Date:** 2026-12-19  
**Owner authorization:** GO Phase 3 isolated environments; production MCP refresh and M4 **NOT AUTHORIZED**  
**Engine gates:** accepted on reported validation ([milestone-m-engine-final-gates.md](milestone-m-engine-final-gates.md))  
**This report is not an independent code audit.**

## Decision snapshot

| Area | Result |
| --- | --- |
| Isolated compatibility canary | **PASS** |
| Isolated clean-break canary | **PASS** |
| In-repo skill/docs migration | **Updated** (skill 0.3.0) |
| ChatGPT assistant-level migration | **NOT COMPLETE** — live connector still stale |
| Trim connector identity | **UNCONFIRMED** |
| Production MCP/API/tunnel | **Unchanged** |
| Immutable RC deploy / M4 | **NOT STARTED** |

## What ran

Isolated stack: `docker-compose.mcp-canary.yml` + `scripts/m_phase3_canary.sh`.

| Isolation control | Value |
| --- | --- |
| Image | `satellite-atlas-synapse:canary` from workspace |
| Compatibility DB | `atlas_synapse_p3_compat_clone` |
| Clean-break DB | `atlas_synapse_p3_cleanbreak_clone` |
| DB role | `atlas_p3_canary` (clone DBs only) |
| Compatibility actor | `canary-assistant` |
| Clean-break actor | `canary-option-b` |
| Compatibility HTTP | `127.0.0.1:5061` token `canary-compat-http-token` |
| Clean-break HTTP | `127.0.0.1:5062` token `canary-cleanbreak-http-token` |
| Production DB guard | `REQUIRE_NON_PRODUCTION_DATABASE=true` |

Raw results: [milestone-m-phase3-canary-raw.json](milestone-m-phase3-canary-raw.json).

## Compatibility canary (`MCP_TOOL_SURFACE=agent`)

| Check | Result |
| --- | --- |
| `tools/list` | **31** tools; legacy writes **and** `stage_changes` / `get_changeset` / `commit_changes` |
| Schema discovery | `stage_changes` schema includes `entities`, `statements`, `commit_policy` |
| Simple stage → preview → commit | READY then COMMITTED |
| Nested `EntityInput` assert | COMMITTED |
| Correction via `supersedes` | COMMITTED |
| Ambiguity | BLOCKED `AMBIGUOUS_ENTITY` |
| Clarification | New `stage_changes` with chosen `subject_entity_id` COMMITTED |
| STALE | `STALE_ASSUMPTIONS` after peer created the same Person |
| Source provenance | ensure + ingest via plan; `get_source_content` returned body |
| B7 ordinary supersede of source-managed statement | BLOCKED |
| B7 source-managed supersede | COMMITTED |
| Ontology draft | `propose_class` → `in_review` |
| Ontology apply via plan | COMMITTED |
| Ontology apply without `ontology.apply` | `UNAUTHORIZED_OPERATION` |
| Async worker | ACCEPTED → worker `--once` → COMMITTED |
| Worker after initiator `knowledge.write` revoke | plan **BLOCKED**, not committed |

## Clean-break canary (`MCP_TOOL_SURFACE=option_b`)

| Check | Result |
| --- | --- |
| `tools/list` | **22** tools; no legacy governed writes |
| Dispatch `assert_statement` / `correct_statement` / `apply_ontology_proposal` | rejected as unknown to the surface |
| Same governed scenarios as compatibility | PASS via `stage_changes` / `get_changeset` / `commit_changes` |
| HTTP `POST /v1/statements` | `409 LEGACY_WRITE_DISABLED` |
| HTTP prepare auto-commit | COMMITTED |
| HTTP ontology read | 200 |

Proposed RC catalog: [milestone-m-phase3-rc-surface.md](milestone-m-phase3-rc-surface.md).

## Authorization / MutationRunner

On the clean-break MCP surface, governed writes cannot be invoked: the tools
are not listed and dispatch rejects them. On clean-break HTTP, the same
MutationRunner governed routes are refused before handler execution.

Learning and TimeEvent writes remain available because they already execute
through prepare/commit. Ontology propose/challenge/semantic clarification
remain draft-review. Conflict resolve/dismiss and feedback remain operational.

Async worker execution uses `plan.actor_id` (the initiating actor). After that
actor lost `knowledge.write`, the worker did **not** commit. Pytest also
asserts the committed entity `created_by_actor_id` equals the initiating actor.

## Regression

| Suite | Result |
| --- | --- |
| Default (`agent` + `HTTP_WRITE_SURFACE=legacy`) | **576 passed** |
| Clean-break env (`option_b` + `HTTP_WRITE_SURFACE=option_b`) | **576 passed** |

Legacy HTTP contract tests pin `HTTP_WRITE_SURFACE=legacy` so they still cover
the production default. Mixed retrieval/admin setup writes now use
`/v1/execution-plans/prepare`.

## Consumer audit

Read-only production `operation_log` (90 days) and runtime:

| Consumer | Evidence | Migration status |
| --- | --- | --- |
| ChatGPT (`MCP_ACTOR_KEY=chatgpt`) | Dominant writer: 738 `assert_statement`, 133 `create_entity`, 101 `assert_batch`, 31 `apply_proposal`, plus correct/retract/provenance/clarification | **Not migrated.** Live tunnel still serves `satellite-atlas-synapse:local` from 2026-12-01. This session did **not** perform assistant-level discovery or invocation. Server-side canary `tools/list` is not ChatGPT migration. |
| `atlas-explorer-cleanup` | 16 assert, 15 create, 6 supersede, 1 merge | HTTP cleanup client; **not migrated**. Explorer **adapter** itself is read-only (`GET` search/entity/neighborhood). |
| `system` / admin | apply/propose/merge/resolve_feedback | Operational/admin path still uses legacy HTTP on production |
| `prod-smoke-reviewer` | `propose_class` only | Draft workflow; preserved on Option B |
| Trim | No `trim` actor | **Unconfirmed.** Shared `chatgpt` actor remains possible. |

In-repo updates:

- Canonical skill + plugin copy now teach Option B (`skill_version` 0.3.0)
- Compatibility note: if live `tools/list` lacks `stage_changes`, the connector is stale; do not claim migration
- Isolated canary scripts and compose
- MCP/HTTP clean-break configuration, production defaults unchanged

Unsupported / still-open consumer workflows:

- Live ChatGPT cannot invoke `stage_changes` until an authorized image refresh
- `atlas-explorer-cleanup` still needs a prepare/commit client before production legacy HTTP removal
- Trim identity still needs owner confirmation
- Advanced investigation tools (`merge_entity`, `create_entity`, `add_evidence` as dedicated names) are absent from Option B; replacements exist on `stage_changes`

No engine defect was opened. Ontology apply on the canary succeeded once
proposals were created in `core` under `Organization` (`in_review`). A
`smoke`/`Thing` propose was rejected by structural gates; that is review-gate
behavior, not a missing tool.

## Production verification

| Check | Result |
| --- | --- |
| `atlas-synapse-api` StartedAt | `2026-12-01T13:16:56Z` unchanged |
| Production MCP container | still the long-running stdio process; `MCP_ACTOR_KEY=chatgpt` |
| Tunnel config mtime | 2026-10-04 (untouched) |
| Production image | `satellite-atlas-synapse:local` (not replaced by `:canary`) |

## Exit

Phase 3 isolated evidence is complete enough to propose the RC surface.
Stopped before:

- production MCP/API refresh
- ChatGPT tunnel rewiring
- immutable RC deployment
- M4 cutover authorization
- removal of legacy interfaces from the running production service

**Production remains NO-GO.**
