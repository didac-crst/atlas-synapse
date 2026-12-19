# Mutation contract audit and TimeEvents remediation

**Date:** 2026-12-19  
**Scope:** every currently exposed mutation tool  
**Production writes:** none. Reproduction used the isolated test database.  
**Production TimeEvents:** the four ChatGPT-created production events were not modified.  
**Calendar synchronization:** out of scope.  
**Independent of Statistics.**

This audit is a prerequisite for the eventual clean-break migration.

## Reported TimeEvents findings

Independent ChatGPT testing persisted and retrieved four production TimeEvents. Two contract issues remained:

1. `dry_run=true` persisted TimeEvents.
2. Retrieval did not guarantee chronological order.

The same silent `dry_run` ignore existed on `stage_changes`, `commit_changes`, and `acknowledge_notifications`. `commit_changes` is the central persistence mechanism of the new architecture.

## Remediation

- TimeEvent upsert/delete honour `dry_run`: prepare with `CommitPolicy.EXPLICIT`, do not commit knowledge rows, return `dry_run=true` and `would_persist=true`.
- A READY plan remains inspectable. Knowledge rows are not written. The READY plan **is** durable operational state.
- `stage_changes` with `dry_run=true` forces explicit staging. `dry_run=true` combined with `commit_policy=auto` is rejected.
- `commit_changes` and `acknowledge_notifications` reject `dry_run`.
- List order is `start_at ASC, id ASC`.
- `offset` is deterministic over an **unchanged** dataset. Concurrent inserts or deletes can skip or repeat rows.
- Optional cursor `after_start_at` + `after_id` continues after the last seen `(start_at, id)` pair.
- Occurrence windows remain half-open `[start, end)`.
- Year/month/day precision accepts an optional IANA `timezone` for local civil bounds, including 23-hour and 25-hour DST days. Omitted timezone keeps the UTC civil calendar. UTC storage of the resulting instants does not by itself preserve a named local civil day.

## Persistence-control rule

No mutation tool may silently ignore a persistence-control parameter.

| Control | Meaning |
| --- | --- |
| `dry_run=true` | Preview; persist no knowledge writes |
| `commit_policy=explicit` | Stage a READY plan |
| `commit_policy=auto` | Prepare and commit in one call |
| omitted / unsupported | Reject; do not ignore |
| conflicting `dry_run=true` and `commit_policy=auto` | Reject |

Long-term contract:

- Explicit staging prepares a plan.
- Explicit commit persists the prepared plan.
- Immediate atomic mutations execute directly.
- Unsupported persistence-control parameters are rejected.

The eventual clean-break surface can remove `dry_run` from `stage_changes`, because staging already means prepare-without-commit. Compatibility consumers keep the documented `dry_run` preview semantics until that cutover.

Where `dry_run` creates a durable READY plan, operational state is persisted even though knowledge is not.

## Matrix of exposed mutation tools

Surfaces: agent compatibility catalog unless noted. HTTP legacy writes remain available while `HTTP_WRITE_SURFACE=legacy`.

| Tool | Architecture | Persistence-control parameters | Actual dry-run / staging behaviour | Idempotency | Target |
| --- | --- | --- | --- | --- | --- |
| `assert_statement` | MutationRunner; constructable path uses prepare/commit | `dry_run` | Honoured: preview, no knowledge persist | request_id + idempotency_key | Keep honouring `dry_run` until clean-break |
| `correct_statement` | same | `dry_run` | Honoured | yes | same |
| `retract_statement` | same | `dry_run` | Honoured | yes | same |
| `assert_batch` | prepare/commit bridge | `dry_run` | Honoured: READY plan, no commit | yes | same |
| `supersede_statement` | MutationRunner (advanced) | `dry_run` | Honoured | yes | retire on clean-break |
| `create_entity` | MutationRunner (advanced) | `dry_run` | Honoured | yes | retire on clean-break |
| `merge_entity` | MutationRunner (advanced) | `dry_run` | Honoured | yes | retire or stage |
| `add_entity_alias` | MutationRunner (advanced) | `dry_run` | Honoured | yes | retire or stage |
| `ensure_source` | MutationRunner | `dry_run` | Honoured | yes | keep until provenance staging is complete |
| `ingest_source_content` | MutationRunner | `dry_run` | Honoured | yes | same |
| `add_evidence` | MutationRunner (advanced) | `dry_run` | Honoured | yes | stage |
| `answer_identity_clarification` | MutationRunner | `dry_run` | Honoured | yes | keep |
| `repair_supersession_integrity` | MutationRunner | `dry_run` | Honoured | yes | keep |
| `propose_class` / `propose_predicate` | MutationRunner | `dry_run` | Honoured | yes | keep draft workflow |
| `propose_constraint` / `propose_alias` / `propose_class_parent` | MutationRunner (advanced) | `dry_run` | Honoured | yes | keep |
| `apply_ontology_proposal` / `apply_proposal` | MutationRunner | `dry_run` | Honoured | yes | keep until apply is staged |
| `challenge_ontology_review` | MutationRunner | `dry_run` | Honoured | yes | keep |
| `answer_semantic_clarification` | MutationRunner | `dry_run` | Honoured | yes | keep |
| `report_feedback` / resolve | MutationRunner | `dry_run` | Honoured | yes | keep |
| `stage_changes` | prepare | `dry_run`, `commit_policy` | `dry_run=true` stages a READY plan; conflict with `auto` is rejected | yes | compatibility `dry_run`; clean-break can drop it |
| `commit_changes` | commit | `dry_run` accepted by envelope | Rejected | yes | reject `dry_run`; commit is the persist action |
| `acknowledge_notifications` | immediate inbox write | `dry_run` accepted | Rejected | envelope present | reject `dry_run` |
| `upsert_time_event` | immediate AUTO prepare/commit | `dry_run` | Honoured | yes | honour `dry_run` |
| `delete_time_event` | immediate AUTO prepare/commit | `dry_run` | Honoured | yes | same |
| Learning mutations (9) | LEARNING_APPLY AUTO | `dry_run` not accepted | Rejected as unknown field | yes | keep reject |
| HTTP legacy writes | same services as MCP | `dry_run` where schema includes it | Same as corresponding service | yes | retire with clean-break |

Regression coverage: `tests/test_mutation_persistence_control.py`, `tests/test_time_events.py`, `tests/test_dry_run.py`, Learning dry-run rejection tests.

## TimeEvents retrieval validation

| Check | Result |
| --- | --- |
| Chronological order | `start_at ASC`, tie-break `id ASC` |
| Offset pagination | Deterministic on an unchanged dataset; **not** stable under concurrent insert/delete |
| Cursor pagination | `after_start_at` + `after_id` continues after the last seen key |
| Interval overlap | `occurrence && tstzrange(window, '[)')` |
| Inclusive/exclusive bounds | stored and queried as half-open `[start_at, end_at)` |
| All-day / reduced precision | year/month/day expand to half-open bounds |
| Local civil day | optional IANA timezone; Madrid DST day can be 23 or 25 hours |
| Default civil calendar | UTC when timezone is omitted |
| Datetime precision | absolute instants; timezone field rejected |
| Combined entity + temporal filters | join on association plus window |

## Production

Production TimeEvents were not written, deleted, or reordered by this audit. Compatibility mode remains. Deploy of this remediation is not authorized until the frozen RC is reviewed.
